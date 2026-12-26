"""Comptes nominatifs des gestionnaires, sessions et migrations Alembic."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from claimpilot.audit import verify_chain
from claimpilot.auth import (
    AuthError,
    PasswordPolicyError,
    create_user,
    hash_password,
    login,
    logout,
    reset_password,
    resolve_session,
    verify_password,
)
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.main import create_app
from claimpilot.models import AuditEvent, UserRole
from claimpilot.settings import Settings

API_DIR = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
PASSWORD = "correct-horse-battery-9"


def test_password_hash_roundtrip() -> None:
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$")
    assert PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password("autre-mot-de-passe", stored)
    assert not verify_password(PASSWORD, "pas-un-hash")


def test_password_policy(session: Session) -> None:
    for weak in ("court", "aaaaaaaaaaaaaaaa", " espaces-autour-1234 "):
        with pytest.raises(PasswordPolicyError):
            create_user(
                session,
                email="a@b.ci",
                full_name="A",
                password=weak,
                role=UserRole.HANDLER,
                created_by="test",
            )


def test_duplicate_email_refused(session: Session) -> None:
    kwargs = {"full_name": "Awa", "password": PASSWORD, "role": UserRole.HANDLER}
    create_user(session, email="Awa@Assureur.ci", created_by="test", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="existe déjà"):
        create_user(session, email=" awa@assureur.ci ", created_by="test", **kwargs)  # type: ignore[arg-type]


def test_login_session_and_logout(session: Session) -> None:
    create_user(
        session,
        email="awa@assureur.ci",
        full_name="Awa K.",
        password=PASSWORD,
        role=UserRole.HANDLER,
        created_by="test",
    )
    result = login(session, "AWA@assureur.ci", PASSWORD, NOW)
    user = resolve_session(session, result.token, NOW + timedelta(hours=1))
    assert user is not None and user.full_name == "Awa K."
    # Le jeton n'est jamais stocké en clair.
    assert result.token not in str([e.payload for e in session.query(AuditEvent)])
    assert resolve_session(session, result.token, NOW + timedelta(hours=13)) is None  # expiré
    logout(session, result.token, NOW + timedelta(hours=2))
    assert resolve_session(session, result.token, NOW + timedelta(hours=2)) is None
    assert verify_chain(session).valid


def test_lockout_after_failed_logins(session: Session) -> None:
    create_user(
        session,
        email="awa@assureur.ci",
        full_name="Awa",
        password=PASSWORD,
        role=UserRole.HANDLER,
        created_by="test",
    )
    for _ in range(5):
        with pytest.raises(AuthError, match="invalides"):
            login(session, "awa@assureur.ci", "mauvais-mot-de-passe", NOW)
    with pytest.raises(AuthError, match="verrouillé"):
        login(session, "awa@assureur.ci", PASSWORD, NOW + timedelta(minutes=5))
    assert login(session, "awa@assureur.ci", PASSWORD, NOW + timedelta(minutes=16)).token


def test_reset_password_unlocks_and_revokes(session: Session) -> None:
    create_user(
        session,
        email="awa@assureur.ci",
        full_name="Awa",
        password=PASSWORD,
        role=UserRole.ADMIN,
        created_by="test",
    )
    old = login(session, "awa@assureur.ci", PASSWORD, NOW)
    for _ in range(5):
        with pytest.raises(AuthError):
            login(session, "awa@assureur.ci", "mauvais-mot-de-passe", NOW)

    new_password = "nouveau-cheval-pile-42"
    with pytest.raises(PasswordPolicyError):
        reset_password(
            session, email="awa@assureur.ci", new_password="court", reset_by="cli", now=NOW
        )
    with pytest.raises(ValueError, match="Aucun compte"):
        reset_password(
            session, email="x@assureur.ci", new_password=new_password, reset_by="cli", now=NOW
        )
    reset_password(
        session, email=" AWA@assureur.ci", new_password=new_password, reset_by="cli", now=NOW
    )

    assert resolve_session(session, old.token, NOW) is None  # ancienne session fermée
    with pytest.raises(AuthError):
        login(session, "awa@assureur.ci", PASSWORD, NOW)
    assert login(session, "awa@assureur.ci", new_password, NOW).token  # déverrouillé
    events = [e.action for e in session.query(AuditEvent)]
    assert "user.password_reset" in events
    assert new_password not in str([e.payload for e in session.query(AuditEvent)])
    assert verify_chain(session).valid


def test_unknown_email_same_message(session: Session) -> None:
    with pytest.raises(AuthError, match="Identifiants invalides"):
        login(session, "personne@assureur.ci", PASSWORD, NOW)


# --- API -------------------------------------------------------------------------------


def _seed_users(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as s:
        for email, name, role in (
            ("admin@assureur.ci", "Admin", UserRole.ADMIN),
            ("awa@assureur.ci", "Awa K.", UserRole.HANDLER),
        ):
            create_user(
                s, email=email, full_name=name, password=PASSWORD, role=role, created_by="test"
            )
        s.commit()
    engine.dispose()


def _login(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_local_bypass_ends_once_accounts_exist(settings: Settings) -> None:
    _seed_users(settings)
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        assert client.get("/claims").status_code == 401
        headers = _login(client, "awa@assureur.ci")
        assert client.get("/claims", headers=headers).status_code == 200
        me = client.get("/auth/me", headers=headers).json()
        assert me == {
            "kind": "user",
            "name": "Awa K.",
            "role": "handler",
            "user_id": me["user_id"],
        }
        assert client.get("/claims", headers={"Authorization": "Bearer faux"}).status_code == 401


def test_admin_routes(settings: Settings) -> None:
    _seed_users(settings)
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        handler = _login(client, "awa@assureur.ci")
        admin = _login(client, "admin@assureur.ci")
        new_user = {"email": "kone@assureur.ci", "full_name": "Koné", "password": PASSWORD}
        assert client.post("/admin/users", json=new_user, headers=handler).status_code == 403
        r = client.post("/admin/users", json=new_user, headers=admin)
        assert r.status_code == 201 and r.json()["role"] == "handler"
        assert "password" not in r.text
        weak = {**new_user, "email": "x@assureur.ci", "password": "court"}
        assert client.post("/admin/users", json=weak, headers=admin).status_code == 422

        kone = _login(client, "kone@assureur.ci")
        r = client.post(f"/admin/users/{r.json()['id']}/disable", headers=admin)
        assert r.status_code == 200 and r.json()["active"] is False
        assert client.get("/claims", headers=kone).status_code == 401  # sessions révoquées

        r = client.post("/auth/login", json={"email": "kone@assureur.ci", "password": PASSWORD})
        assert r.status_code == 401
        assert len(client.get("/admin/users", headers=admin).json()) == 3


def test_logout_revokes_token(settings: Settings) -> None:
    _seed_users(settings)
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        headers = _login(client, "awa@assureur.ci")
        assert client.post("/auth/logout", headers=headers).status_code == 204
        assert client.get("/claims", headers=headers).status_code == 401


def test_login_failures_are_persisted(settings: Settings) -> None:
    _seed_users(settings)
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        for _ in range(5):
            r = client.post("/auth/login", json={"email": "awa@assureur.ci", "password": "nonnon"})
            assert r.status_code == 401
        r = client.post("/auth/login", json={"email": "awa@assureur.ci", "password": PASSWORD})
        assert r.status_code == 401 and "verrouillé" in r.json()["detail"]


# --- migrations ------------------------------------------------------------------------


def test_migrations_match_models(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = make_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == [], f"Schéma et migrations divergent : `alembic revision --autogenerate` {diff}"

    command.downgrade(cfg, "base")
