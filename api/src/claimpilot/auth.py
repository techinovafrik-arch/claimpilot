"""Comptes des gestionnaires : mots de passe, sessions, verrouillage.

- Mots de passe hachés avec scrypt (bibliothèque standard), sel aléatoire par compte.
- Session = jeton aléatoire remis une seule fois au client ; la base ne garde que son SHA-256.
- 5 échecs de connexion → compte verrouillé 15 minutes. Les messages d'erreur ne disent pas
  si l'email existe.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from claimpilot.audit import append_event
from claimpilot.models import AuthSession, User, UserRole

SESSION_TTL = timedelta(hours=12)
MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
MIN_PASSWORD_LENGTH = 12

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1
_SCRYPT_MAXMEM = 64 * 1024 * 1024


class AuthError(Exception):
    """Échec d'authentification (message volontairement générique)."""


class PasswordPolicyError(ValueError):
    pass


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Mot de passe trop court : {MIN_PASSWORD_LENGTH} caractères minimum."
        )
    if password.strip() != password or len(set(password)) < 5:
        raise PasswordPolicyError("Mot de passe trop simple.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, maxmem=_SCRYPT_MAXMEM
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, digest_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=_SCRYPT_MAXMEM,
        )
    except ValueError:
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


# Hash factice : une tentative sur un email inconnu coûte autant qu'un vrai essai.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    return email.strip().lower()


def create_user(
    session: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    role: UserRole,
    created_by: str,
) -> User:
    check_password_policy(password)
    email = normalize_email(email)
    if "@" not in email or len(email) > 254:
        raise ValueError("Email invalide.")
    if session.scalars(select(User).where(User.email == email)).first():
        raise ValueError("Un compte existe déjà pour cet email.")
    user = User(
        email=email,
        full_name=full_name.strip()[:100],
        password_hash=hash_password(password),
        role=role,
    )
    session.add(user)
    session.flush()
    append_event(
        session,
        actor=created_by,
        action="user.created",
        entity_type="user",
        entity_id=user.id,
        payload={"role": role.value},
    )
    return user


@dataclass(frozen=True)
class LoginResult:
    token: str
    expires_at: datetime
    user: User


def login(session: Session, email: str, password: str, now: datetime) -> LoginResult:
    user = session.scalars(select(User).where(User.email == normalize_email(email))).first()
    if user is None or not user.active:
        verify_password(password, _DUMMY_HASH)
        raise AuthError("Identifiants invalides.")
    if user.locked_until is not None and _aware(user.locked_until) > now:
        raise AuthError("Compte temporairement verrouillé. Réessayez plus tard.")
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.locked_until = now + LOCKOUT
            user.failed_logins = 0
            append_event(
                session,
                actor="auth",
                action="user.locked",
                entity_type="user",
                entity_id=user.id,
                payload={},
            )
        raise AuthError("Identifiants invalides.")

    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    token = secrets.token_urlsafe(32)
    expires_at = now + SESSION_TTL
    session.add(AuthSession(user_id=user.id, token_hash=_token_hash(token), expires_at=expires_at))
    append_event(
        session,
        actor=f"user:{user.id}",
        action="user.login",
        entity_type="user",
        entity_id=user.id,
        payload={},
    )
    session.flush()
    return LoginResult(token=token, expires_at=expires_at, user=user)


def resolve_session(session: Session, token: str, now: datetime) -> User | None:
    record = session.scalars(
        select(AuthSession).where(AuthSession.token_hash == _token_hash(token))
    ).first()
    if record is None or record.revoked_at is not None or _aware(record.expires_at) <= now:
        return None
    user = record.user
    return user if user.active else None


def logout(session: Session, token: str, now: datetime) -> None:
    record = session.scalars(
        select(AuthSession).where(AuthSession.token_hash == _token_hash(token))
    ).first()
    if record is not None and record.revoked_at is None:
        record.revoked_at = now
        session.flush()


def revoke_all_sessions(session: Session, user: User, now: datetime) -> None:
    for record in session.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)
        )
    ):
        record.revoked_at = now
    session.flush()


def reset_password(
    session: Session, *, email: str, new_password: str, reset_by: str, now: datetime
) -> User:
    """Nouveau mot de passe : déverrouille le compte et ferme toutes ses sessions ouvertes."""
    check_password_policy(new_password)
    user = session.scalars(select(User).where(User.email == normalize_email(email))).first()
    if user is None:
        raise ValueError("Aucun compte pour cet email.")
    user.password_hash = hash_password(new_password)
    user.failed_logins = 0
    user.locked_until = None
    revoke_all_sessions(session, user, now)
    append_event(
        session,
        actor=reset_by,
        action="user.password_reset",
        entity_type="user",
        entity_id=user.id,
        payload={},
    )
    return user


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
