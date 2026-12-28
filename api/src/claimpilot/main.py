"""Application FastAPI ClaimPilot.

Lancement : uvicorn claimpilot.main:create_app --factory --reload
"""

import hmac
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import anthropic
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from claimpilot import __version__
from claimpilot.audit import append_event, mask_phone, verify_chain
from claimpilot.auth import (
    AuthError,
    PasswordPolicyError,
    create_user,
    login,
    logout,
    resolve_session,
    revoke_all_sessions,
)
from claimpilot.channels.base import InboundMessage, NullTranscriber, Transcriber
from claimpilot.channels.sms import SmsGateway, SmsService, build_gateway
from claimpilot.channels.ussd import UssdMenu
from claimpilot.channels.whatsapp import (
    CloudApiClient,
    WhatsAppClient,
    WhatsAppInbound,
    parse_webhook,
    to_inbound,
    verify_signature,
)
from claimpilot.connectors.policy_import import (
    ChainedPolicySource,
    DbPolicySource,
    parse_policies_csv,
    store_policies,
)
from claimpilot.connectors.policy_source import MockPolicySource, PolicyRecord, PolicySource
from claimpilot.core.extraction import ClaudeExtractor, Extractor, RuleBasedExtractor
from claimpilot.core.fnol import FnolEngine
from claimpilot.core.kpi import Kpis, compute_kpis
from claimpilot.core.pilot import fast_track_enabled, pilot_state, set_fast_track
from claimpilot.core.privacy import PrivacyError, erase_subject, export_subject, purge_expired
from claimpilot.core.review import ReviewAction, ReviewError, latest_decision, review
from claimpilot.core.triage import TriageService
from claimpilot.core.vision import ClaudeVision, NullVision, Vision
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.demo import StoredDemoVision
from claimpilot.markets.base import (
    MarketConfig,
    check_hosting,
    list_market_codes,
    load_market,
    normalize_phone,
)
from claimpilot.models import (
    Channel,
    Claim,
    ClaimStatus,
    Conversation,
    PartyRole,
    SmsMessage,
    TriageCategory,
    TriageDecision,
    User,
    UserRole,
)
from claimpilot.settings import LOCAL_DEV_REGION, Settings, get_settings
from claimpilot.storage import LocalFileStorage, Storage

logger = logging.getLogger("claimpilot")


class HostingPolicyError(RuntimeError):
    pass


_SECRET_QUERY_RE = re.compile(r"((?:hub[._])?verify_token=)[^&\s\"]*")


class RedactSecretsFilter(logging.Filter):
    """Masque le jeton de vérification Meta dans le journal d'accès (il arrive dans l'URL)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args and isinstance(record.args, tuple):
            record.args = tuple(
                _SECRET_QUERY_RE.sub(r"\1***", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


def install_log_redaction() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactSecretsFilter) for f in access.filters):
        access.addFilter(RedactSecretsFilter())


def build_extractor(settings: Settings) -> Extractor:
    rules = RuleBasedExtractor()
    if settings.extractor == "rules":
        return rules
    return ClaudeExtractor(
        anthropic.Anthropic(),
        model=settings.anthropic_model,
        effort=settings.anthropic_effort,
        fallback=rules,
    )


def build_vision(settings: Settings, storage: Storage) -> Vision:
    if settings.vision == "none":
        return NullVision()
    if settings.vision == "demo":
        return StoredDemoVision(storage)
    return ClaudeVision(
        anthropic.Anthropic(), model=settings.anthropic_model, effort=settings.vision_effort
    )


def build_whatsapp_client(settings: Settings) -> WhatsAppClient | None:
    if not (settings.whatsapp_access_token and settings.whatsapp_phone_number_id):
        return None
    return CloudApiClient(
        access_token=settings.whatsapp_access_token.get_secret_value(),
        phone_number_id=settings.whatsapp_phone_number_id,
        api_version=settings.whatsapp_api_version,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    install_log_redaction()
    market = load_market(settings.market)
    issues = check_hosting(market, settings.hosting_region)
    if issues:
        if settings.strict_hosting:
            raise HostingPolicyError("; ".join(issues))
        for issue in issues:
            logger.warning(issue)

    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Dev local : tables créées automatiquement. Ailleurs : migrations Alembic.
        if settings.schema_auto_created:
            Base.metadata.create_all(engine)
        yield
        engine.dispose()

    app = FastAPI(title="ClaimPilot API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.state.settings = settings
    app.state.market = market
    app.state.session_factory = session_factory
    db_policies = DbPolicySource(session_factory, market)
    app.state.policy_source = (
        ChainedPolicySource([db_policies, MockPolicySource.from_market(market)])
        if settings.policy_fixtures_enabled
        else db_policies
    )
    app.state.extractor = build_extractor(settings)
    app.state.storage = LocalFileStorage(settings.storage_dir)
    app.state.vision = build_vision(settings, app.state.storage)
    app.state.transcriber = build_transcriber(settings)
    app.state.whatsapp_client = build_whatsapp_client(settings)
    app.state.sms_gateway = build_gateway(settings.sms_provider)
    app.state.now = lambda: datetime.now(UTC)

    _register_routes(app)
    return app


def build_triage(app: FastAPI, session: Session) -> TriageService:
    state = app.state
    vision: Vision = state.vision
    storage: Storage = state.storage
    now: Callable[[], datetime] = state.now
    return TriageService(
        session,
        market=state.market,
        policy_source=state.policy_source,
        vision=vision,
        storage=storage,
        now=now,
    )


def build_transcriber(settings: Settings) -> Transcriber:
    """Notes vocales. Aucun service n'est branché tant que le test sur des vocaux réels
    (français ivoirien, dioula, baoulé) n'a pas désigné un service fiable : voir
    docs/exploitation.md. Un service se branche ici en implémentant `Transcriber`."""
    if settings.transcriber == "none":
        return NullTranscriber()
    raise ValueError(f"Transcription inconnue : {settings.transcriber}")


def build_sms(app: FastAPI, session: Session) -> SmsService:
    state = app.state
    settings: Settings = state.settings
    market: MarketConfig = state.market
    gateway: SmsGateway = state.sms_gateway
    return SmsService(
        session,
        gateway,
        sender_id=settings.sms_sender_id,
        timezone=market.timezone,
        now=state.now,
    )


def build_engine(app: FastAPI, session: Session) -> FnolEngine:
    state = app.state
    extractor: Extractor = state.extractor
    storage: Storage = state.storage
    transcriber: Transcriber = state.transcriber
    now: Callable[[], datetime] = state.now
    return FnolEngine(
        session,
        market=state.market,
        policy_source=state.policy_source,
        extractor=extractor,
        storage=storage,
        transcriber=transcriber,
        now=now,
        triage=build_triage(app, session),
        on_submitted=build_sms(app, session).acknowledge,
        fast_track=lambda: fast_track_enabled(session),
    )


class SmsIn(BaseModel):
    from_: str = Field(alias="from", min_length=3, max_length=32)
    text: str = Field(default="", max_length=2000)
    id: str | None = Field(default=None, max_length=200)  # identifiant côté passerelle


class SmsReplyOut(BaseModel):
    replies: list[str]
    claim_id: str | None
    state: str | None = None
    duplicate: bool = False


class UssdIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=3, max_length=32)
    text: str = Field(default="", max_length=200)


class SmsOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    direction: str
    phone: str
    text: str
    purpose: str
    status: str
    provider: str
    error: str | None
    claim_id: str | None
    created_at: datetime


def _process_sms(app: FastAPI, body: SmsIn) -> SmsReplyOut:
    """SMS entrant : même moteur de déclaration que WhatsApp, réponses renvoyées par SMS."""
    market: MarketConfig = app.state.market
    phone = normalize_phone(market, body.from_)
    if phone is None:
        raise HTTPException(422, "Numéro d'expéditeur invalide.")
    factory: sessionmaker[Session] = app.state.session_factory
    with factory() as session:
        sms = build_sms(app, session)
        if sms.record_inbound(phone, body.text, body.id) is None:
            return SmsReplyOut(replies=[], claim_id=None, duplicate=True)
        result = build_engine(app, session).handle(
            InboundMessage(
                channel=Channel.SMS,
                sender_id=phone,
                sender_phone=phone,
                text=body.text,
                external_message_id=f"sms:{body.id}" if body.id else None,
            )
        )
        for reply in result.replies:
            sms.send(phone, reply, purpose="reply", claim_id=result.claim_id)
        session.commit()
    return SmsReplyOut(replies=result.replies, claim_id=result.claim_id, state=result.state)


MAX_IMPORT_BYTES = 5 * 1024 * 1024


class ImportErrorOut(BaseModel):
    line: int
    message: str


class PolicyImportOut(BaseModel):
    rows: int
    policies: int
    dry_run: bool
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    errors: list[ImportErrorOut] = []


def _import_policies(app: FastAPI, text: str, admin: "Principal", dry_run: bool) -> PolicyImportOut:
    market: MarketConfig = app.state.market
    parsed = parse_policies_csv(text, market)
    out = PolicyImportOut(
        rows=parsed.rows,
        policies=len(parsed.records),
        dry_run=dry_run,
        errors=[ImportErrorOut(line=e.line, message=e.message) for e in parsed.errors[:200]],
    )
    if parsed.errors or dry_run:
        return out
    factory: sessionmaker[Session] = app.state.session_factory
    with factory() as session:
        summary = store_policies(session, parsed.records, market, actor=admin.actor)
        session.commit()
    return out.model_copy(
        update={
            "created": summary.created,
            "updated": summary.updated,
            "unchanged": summary.unchanged,
        }
    )


def _process_ussd(app: FastAPI, body: UssdIn) -> str:
    factory: sessionmaker[Session] = app.state.session_factory
    with factory() as session:
        menu = UssdMenu(
            session, build_engine(app, session), build_sms(app, session), app.state.market
        )
        reply = menu.handle(body.session_id, body.phone, body.text)
        session.commit()
    return reply.render()


def process_whatsapp(app: FastAPI, messages: list[WhatsAppInbound]) -> None:
    """Traite les messages WhatsApp hors de la requête webhook (Meta attend un 200 rapide)."""
    client: WhatsAppClient | None = app.state.whatsapp_client
    factory: sessionmaker[Session] = app.state.session_factory
    if client is None:
        logger.error("WhatsApp non configuré : %d message(s) ignoré(s)", len(messages))
        return
    for wa in messages:
        inbound = to_inbound(wa, client)
        with factory() as session:
            try:
                result = build_engine(app, session).handle(inbound)
                session.commit()
            except Exception:
                session.rollback()
                logger.exception("Échec du traitement du message %s", wa.message_id)
                continue
        # Envoi après commit : en cas d'échec d'envoi, l'état reste cohérent.
        for reply in result.replies:
            try:
                client.send_text(wa.sender_id, reply)
            except Exception:
                logger.exception("Échec de l'envoi WhatsApp vers %s", mask_phone(wa.sender_id))
                break


# --- dépendances -------------------------------------------------------------------------


def get_session(request: Request) -> Iterator[Session]:
    session: Session = request.app.state.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_market(request: Request) -> MarketConfig:
    market: MarketConfig = request.app.state.market
    return market


def get_policy_source(request: Request) -> PolicySource:
    source: PolicySource = request.app.state.policy_source
    return source


@dataclass(frozen=True)
class Principal:
    """Qui appelle le back-office : un gestionnaire connecté, un service, ou ce poste."""

    kind: Literal["user", "service", "local"]
    name: str
    role: UserRole
    user_id: str | None = None

    @property
    def actor(self) -> str:
        return f"user:{self.user_id}" if self.user_id else self.kind


def require_handler(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    authorization: Annotated[str | None, Header(max_length=300)] = None,
    x_handler_key: Annotated[str | None, Header(max_length=200)] = None,
) -> Principal:
    """Routes du back-office (lecture des dossiers, revue, chat de démo).

    1. `Authorization: Bearer <jeton>` : session d'un gestionnaire (compte nominatif).
    2. `X-Handler-Key` : clé de service (scripts, intégrations), si configurée.
    3. Sinon, seulement pour démarrer : en local-dev, connexion directe depuis ce poste
       (pas de tunnel ni de proxy), tant qu'aucun compte ni clé n'existe.
    """
    settings: Settings = request.app.state.settings
    now: datetime = request.app.state.now()
    if authorization:
        scheme, _, token = authorization.partition(" ")
        user = resolve_session(session, token.strip(), now) if scheme.lower() == "bearer" else None
        if user is None:
            raise HTTPException(401, "Session expirée ou invalide.")
        return Principal("user", user.full_name, user.role, user.id)

    expected = settings.handler_api_key
    if x_handler_key is not None:
        if expected is None or not hmac.compare_digest(
            x_handler_key.encode(), expected.get_secret_value().encode()
        ):
            raise HTTPException(401, "Clé de service invalide.")
        return Principal("service", "service", UserRole.ADMIN)

    has_users = session.scalar(select(func.count()).select_from(User)) or 0
    if expected is None and not has_users:
        if settings.hosting_region != LOCAL_DEV_REGION:
            raise HTTPException(503, "Accès gestionnaire non configuré.")
        if _is_direct_local(request):
            return Principal("local", "poste local", UserRole.ADMIN)
    raise HTTPException(401, "Connexion requise.")


def require_admin(principal: Annotated[Principal, Depends(require_handler)]) -> Principal:
    if principal.role != UserRole.ADMIN:
        raise HTTPException(403, "Réservé aux administrateurs.")
    return principal


_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "cf-ray")


def _is_direct_local(request: Request) -> bool:
    host = request.client.host if request.client else None
    if host not in _LOOPBACK:
        return False
    return not any(h in request.headers for h in _PROXY_HEADERS)


SessionDep = Annotated[Session, Depends(get_session)]
MarketDep = Annotated[MarketConfig, Depends(get_market)]
PolicySourceDep = Annotated[PolicySource, Depends(get_policy_source)]
HandlerDep = Depends(require_handler)
PrincipalDep = Annotated[Principal, Depends(require_handler)]
AdminDep = Annotated[Principal, Depends(require_admin)]

# Ordre de la file : d'abord ce qui touche des personnes, puis les soupçons, puis le reste.
QUEUE_ORDER = {
    TriageCategory.PRIORITY: 0,
    TriageCategory.POTENTIAL_FRAUD: 1,
    TriageCategory.COMPLEX: 2,
    TriageCategory.SIMPLE: 3,
}


# --- schémas -----------------------------------------------------------------------------


class MarketSummary(BaseModel):
    code: str
    name: str
    enabled: bool


class ClaimSummary(BaseModel):
    id: str
    claim_number: str | None
    status: ClaimStatus
    channel: str
    policy_number: str | None
    flags: list[str]
    created_at: datetime
    triage_category: str | None
    severity: str | None = None
    fraud_score: float | None = None
    coverage_status: str | None = None
    estimated_amount_minor: int | None = None
    loss_type: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None


class DecisionOut(BaseModel):
    id: int
    category: str
    severity: str
    fraud_score: float
    reasons: list[str]
    decided_by: str
    model_version: str | None
    coverage: dict[str, Any]
    signals: list[dict[str, Any]]
    estimated_amount_minor: int | None
    payable_minor: int | None
    note: str | None
    created_at: datetime


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str
    role: UserRole
    active: bool
    last_login_at: datetime | None


class LoginOut(BaseModel):
    token: str
    expires_at: datetime
    user: UserOut


class MeOut(BaseModel):
    kind: str
    name: str
    role: UserRole
    user_id: str | None


class UserCreateIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    full_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)
    role: UserRole = UserRole.HANDLER


def _user_out(u: User) -> UserOut:
    return UserOut(
        id=u.id,
        email=u.email,
        full_name=u.full_name,
        role=u.role,
        active=u.active,
        last_login_at=u.last_login_at,
    )


class ReviewIn(BaseModel):
    # Ignoré pour un gestionnaire connecté : son nom vient de son compte.
    handler: str | None = Field(default=None, min_length=1, max_length=100)
    action: ReviewAction
    category: TriageCategory | None = None
    note: str | None = Field(default=None, max_length=2000)


class TranscriptLine(BaseModel):
    role: str
    content: str
    created_at: datetime


class ClaimDetail(ClaimSummary):
    occurred_at: datetime | None
    location_text: str | None
    latitude: float | None
    longitude: float | None
    description: str | None
    has_injuries: bool | None
    third_party_involved: bool | None
    third_party_plate: str | None
    police_report_available: bool | None
    vehicle_drivable: bool | None
    submitted_at: datetime | None
    csat_score: int | None
    anonymized_at: datetime | None
    attachments: list[dict[str, Any]]
    conversation_state: str | None
    transcript: list[TranscriptLine]
    decisions: list[DecisionOut]
    currency: str


class AuditVerification(BaseModel):
    valid: bool
    count: int
    first_broken_seq: int | None


class DevChatIn(BaseModel):
    user: str = Field(min_length=1, max_length=64)
    text: str | None = Field(default=None, max_length=4000)
    phone: str | None = Field(default=None, max_length=32)
    latitude: float | None = None
    longitude: float | None = None


class DevChatOut(BaseModel):
    replies: list[str]
    state: str
    claim_id: str | None


def _summary(c: Claim) -> dict[str, Any]:
    latest = latest_decision(c)
    return {
        "id": c.id,
        "claim_number": c.claim_number,
        "status": c.status,
        "channel": c.channel.value,
        "policy_number": c.policy_number,
        "flags": list(c.flags or []),
        "created_at": c.created_at,
        "triage_category": latest.category.value if latest else None,
        "severity": latest.severity.value if latest else None,
        "fraud_score": latest.fraud_score if latest else None,
        "coverage_status": (latest.coverage or {}).get("status") if latest else None,
        "estimated_amount_minor": c.estimated_amount_minor,
        "loss_type": c.loss_type.value if c.loss_type else None,
        "reviewed_by": c.reviewed_by,
        "reviewed_at": c.reviewed_at,
    }


def _decision(d: TriageDecision) -> dict[str, Any]:
    return {
        "id": d.id,
        "category": d.category.value,
        "severity": d.severity.value,
        "fraud_score": d.fraud_score,
        "reasons": list(d.reasons or []),
        "decided_by": d.decided_by.value,
        "model_version": d.model_version,
        "coverage": dict(d.coverage or {}),
        "signals": list(d.signals or []),
        "estimated_amount_minor": d.estimated_amount_minor,
        "payable_minor": d.payable_minor,
        "note": d.note,
        "created_at": d.created_at,
    }


# Revue → SMS de suivi à l'assuré (reclasser ne change rien pour lui : pas de message).
_STATUS_SMS = {ReviewAction.APPROVE: "status_approved", ReviewAction.CLOSE: "status_closed"}


class PilotOut(BaseModel):
    fast_track_enabled: bool
    fast_track_available: bool  # le marché a des textes de voie rapide
    updated_by: str | None
    updated_at: datetime | None


class PilotIn(BaseModel):
    fast_track_enabled: bool
    reason: str | None = Field(default=None, max_length=300)


class SubjectIn(BaseModel):
    phone: str = Field(min_length=3, max_length=32)


class EraseIn(SubjectIn):
    reason: str = Field(min_length=5, max_length=300)  # ex. « demande écrite du 12/01 »


class ErasureOut(BaseModel):
    claims: int
    sms: int
    files: int
    claim_numbers: list[str] = []


def _subject_phone(market: MarketConfig, raw: str) -> str:
    phone = normalize_phone(market, raw)
    if phone is None:
        raise HTTPException(422, "Numéro de téléphone invalide.")
    return phone


def _queue_key(c: Claim) -> tuple[int, int, float]:
    """Non validés d'abord, puis par catégorie, puis du plus ancien au plus récent."""
    latest = latest_decision(c)
    reviewed = 1 if c.reviewed_at is not None or c.status == ClaimStatus.CLOSED else 0
    rank = QUEUE_ORDER.get(latest.category, 9) if latest else 8
    created = c.created_at.timestamp() if c.created_at else 0.0
    return reviewed, rank, created


# --- routes ------------------------------------------------------------------------------


def _register_routes(app: FastAPI) -> None:
    @app.get("/health")
    def health(market: MarketDep) -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "market": market.code}

    @app.get("/markets", response_model=list[MarketSummary])
    def markets() -> list[MarketSummary]:
        result = []
        for code in list_market_codes():
            m = load_market(code)
            result.append(MarketSummary(code=m.code, name=m.name, enabled=m.enabled))
        return result

    @app.get("/market", response_model=MarketConfig)
    def current_market(market: MarketDep) -> MarketConfig:
        return market

    @app.get(
        "/policies/lookup", response_model=list[PolicyRecord], dependencies=[HandlerDep]
    )
    def lookup_policy(
        session: SessionDep,
        source: PolicySourceDep,
        number: Annotated[str | None, Query(max_length=64)] = None,
        phone: Annotated[str | None, Query(max_length=32)] = None,
        plate: Annotated[str | None, Query(max_length=32)] = None,
    ) -> list[PolicyRecord]:
        criteria = {"number": number, "phone": phone, "plate": plate}
        provided = {k: v for k, v in criteria.items() if v}
        if len(provided) != 1:
            raise HTTPException(422, "Fournir exactement un critère : number, phone ou plate.")
        ((key, value),) = provided.items()

        if key == "number":
            found = source.find_by_number(value)
            records = [found] if found else []
        elif key == "phone":
            records = source.find_by_phone(value)
        else:
            records = source.find_by_plate(value)

        # Le journal ne contient pas la donnée personnelle brute.
        logged_value = mask_phone(value) if key == "phone" else value
        append_event(
            session,
            actor="api",
            action="policy.lookup",
            entity_type="policy",
            payload={"by": key, "query": logged_value, "matches": len(records)},
        )
        session.commit()
        if not records:
            raise HTTPException(404, "Aucune police trouvée.")
        return records

    # --- comptes ------------------------------------------------------------------------

    @app.post("/auth/login", response_model=LoginOut)
    def auth_login(body: LoginIn, request: Request, session: SessionDep) -> LoginOut:
        try:
            result = login(session, body.email, body.password, request.app.state.now())
        except AuthError as exc:
            session.commit()  # garder le compteur d'échecs et le verrouillage
            raise HTTPException(401, str(exc)) from exc
        return LoginOut(
            token=result.token, expires_at=result.expires_at, user=_user_out(result.user)
        )

    @app.post("/auth/logout", status_code=204)
    def auth_logout(
        request: Request,
        session: SessionDep,
        authorization: Annotated[str | None, Header(max_length=300)] = None,
    ) -> None:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            logout(session, token.strip(), request.app.state.now())

    @app.get("/auth/me", response_model=MeOut)
    def auth_me(principal: PrincipalDep) -> MeOut:
        return MeOut(
            kind=principal.kind,
            name=principal.name,
            role=principal.role,
            user_id=principal.user_id,
        )

    @app.get("/admin/users", response_model=list[UserOut])
    def list_users(session: SessionDep, _admin: AdminDep) -> list[UserOut]:
        return [_user_out(u) for u in session.scalars(select(User).order_by(User.email))]

    @app.post("/admin/users", response_model=UserOut, status_code=201)
    def add_user(body: UserCreateIn, session: SessionDep, admin: AdminDep) -> UserOut:
        try:
            user = create_user(
                session,
                email=body.email,
                full_name=body.full_name,
                password=body.password,
                role=body.role,
                created_by=admin.actor,
            )
        except (PasswordPolicyError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return _user_out(user)

    @app.post("/admin/users/{user_id}/disable", response_model=UserOut)
    def disable_user(
        user_id: str, request: Request, session: SessionDep, admin: AdminDep
    ) -> UserOut:
        user = session.get(User, user_id)
        if user is None:
            raise HTTPException(404, "Compte introuvable.")
        if admin.user_id == user.id:
            raise HTTPException(409, "Impossible de désactiver son propre compte.")
        user.active = False
        revoke_all_sessions(session, user, request.app.state.now())
        append_event(
            session,
            actor=admin.actor,
            action="user.disabled",
            entity_type="user",
            entity_id=user.id,
            payload={},
        )
        return _user_out(user)

    @app.post("/admin/policies/import", response_model=PolicyImportOut)
    async def import_policies(
        request: Request,
        admin: AdminDep,
        dry_run: Annotated[bool, Query()] = False,
    ) -> PolicyImportOut:
        """Corps : le fichier CSV brut (Content-Type text/csv). Tout ou rien."""
        raw = await request.body()
        if len(raw) > MAX_IMPORT_BYTES:
            raise HTTPException(413, "Fichier trop volumineux (5 Mo maximum).")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(422, "Encodage non UTF-8 : réenregistrer le CSV en UTF-8.") from exc
        return await run_in_threadpool(_import_policies, request.app, text, admin, dry_run)

    # --- pilote et données personnelles -------------------------------------------------

    def _pilot_out(session: Session, market: MarketConfig) -> PilotOut:
        state = pilot_state(session)
        author = state.updated_by
        # Le journal garde l'identifiant ; l'écran montre le nom de la personne.
        if author and author.startswith("user:"):
            user = session.get(User, author.removeprefix("user:"))
            author = user.full_name if user else author
        return PilotOut(
            fast_track_enabled=state.fast_track_enabled,
            fast_track_available=bool(market.fast_track_next_steps),
            updated_by=author,
            updated_at=state.updated_at,
        )

    @app.get("/admin/pilot", response_model=PilotOut, dependencies=[HandlerDep])
    def get_pilot(session: SessionDep, market: MarketDep) -> PilotOut:
        return _pilot_out(session, market)

    @app.post("/admin/pilot", response_model=PilotOut)
    def update_pilot(
        body: PilotIn, request: Request, session: SessionDep, market: MarketDep, admin: AdminDep
    ) -> PilotOut:
        if body.fast_track_enabled and not market.fast_track_next_steps:
            raise HTTPException(409, "Ce marché n'a pas de textes de voie rapide.")
        set_fast_track(
            session,
            body.fast_track_enabled,
            actor=admin.actor,
            now=request.app.state.now(),
            reason=body.reason,
        )
        return _pilot_out(session, market)

    @app.post("/admin/privacy/export")
    def privacy_export(
        body: SubjectIn, session: SessionDep, market: MarketDep, admin: AdminDep
    ) -> dict[str, Any]:
        """POST et non GET : le numéro ne doit pas apparaître dans les URL ni les journaux."""
        return export_subject(session, _subject_phone(market, body.phone), actor=admin.actor)

    @app.post("/admin/privacy/erase", response_model=ErasureOut)
    def privacy_erase(
        body: EraseIn, request: Request, session: SessionDep, market: MarketDep, admin: AdminDep
    ) -> ErasureOut:
        try:
            result = erase_subject(
                session,
                _subject_phone(market, body.phone),
                storage=request.app.state.storage,
                now=request.app.state.now(),
                actor=admin.actor,
                reason=body.reason,
            )
        except PrivacyError as exc:
            raise HTTPException(409, str(exc)) from exc
        return ErasureOut(**vars(result))

    @app.post("/admin/privacy/purge", response_model=ErasureOut)
    def privacy_purge(
        request: Request, session: SessionDep, market: MarketDep, admin: AdminDep
    ) -> ErasureOut:
        result = purge_expired(
            session,
            storage=request.app.state.storage,
            now=request.app.state.now(),
            retention_days=market.data_protection.retention_days,
            draft_retention_days=market.data_protection.draft_retention_days,
            actor=admin.actor,
        )
        return ErasureOut(**vars(result))

    @app.get("/kpi", response_model=Kpis, dependencies=[HandlerDep])
    def kpi(
        request: Request,
        session: SessionDep,
        market: MarketDep,
        days: Annotated[int, Query(ge=1, le=366)] = 30,
    ) -> Kpis:
        return compute_kpis(
            session, now=request.app.state.now(), days=days, timezone=market.timezone
        )

    # --- dossiers ------------------------------------------------------------------------

    @app.get("/claims", response_model=list[ClaimSummary], dependencies=[HandlerDep])
    def list_claims(
        session: SessionDep,
        view: Annotated[Literal["recent", "queue"], Query()] = "recent",
        category: TriageCategory | None = None,
        status: ClaimStatus | None = None,
    ) -> list[dict[str, Any]]:
        query = select(Claim).order_by(Claim.created_at.desc()).limit(500)
        if status is not None:
            query = query.where(Claim.status == status)
        claims = list(session.scalars(query))
        if category is not None:
            claims = [
                c
                for c in claims
                if (d := latest_decision(c)) is not None and d.category == category
            ]
        if view == "queue":
            # La file : dossiers déclarés et pas encore clôturés (ni conversations en cours,
            # ni dossiers terminés : ceux-là restent dans « Toutes »), sauf si l'appelant
            # demande explicitement un statut.
            claims = sorted(
                (
                    c
                    for c in claims
                    if c.submitted_at is not None
                    and (status is not None or c.status != ClaimStatus.CLOSED)
                ),
                key=_queue_key,
            )
        return [_summary(c) for c in claims[:100]]

    @app.post("/claims/{claim_id}/review", response_model=DecisionOut)
    def review_claim(
        claim_id: str,
        body: ReviewIn,
        request: Request,
        session: SessionDep,
        principal: PrincipalDep,
    ) -> dict[str, Any]:
        claim = session.get(Claim, claim_id)
        if claim is None:
            raise HTTPException(404, "Sinistre introuvable.")
        handler = principal.name if principal.kind == "user" else (body.handler or principal.name)
        try:
            decision = review(
                session,
                claim,
                handler=handler,
                action=body.action,
                category=body.category,
                note=body.note,
                now=request.app.state.now(),
                actor=principal.actor if principal.kind == "user" else None,
            )
        except ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc
        purpose = _STATUS_SMS.get(body.action)
        if purpose:
            build_sms(request.app, session).notify_status(claim, purpose)
        return _decision(decision)

    @app.post("/claims/{claim_id}/triage", response_model=DecisionOut, dependencies=[HandlerDep])
    def retriage_claim(claim_id: str, request: Request, session: SessionDep) -> dict[str, Any]:
        claim = session.get(Claim, claim_id)
        if claim is None:
            raise HTTPException(404, "Sinistre introuvable.")
        decision = build_triage(request.app, session).run(claim)
        if decision is None:
            raise HTTPException(409, "Dossier non déclaré ou clôturé : pas de triage.")
        return _decision(decision)

    @app.get("/claims/{claim_id}", response_model=ClaimDetail, dependencies=[HandlerDep])
    def claim_detail(claim_id: str, session: SessionDep, market: MarketDep) -> dict[str, Any]:
        claim = session.get(Claim, claim_id)
        if claim is None:
            raise HTTPException(404, "Sinistre introuvable.")
        conv = session.scalars(
            select(Conversation).where(Conversation.claim_id == claim.id).limit(1)
        ).first()
        third = next((p for p in claim.parties if p.role == PartyRole.THIRD_PARTY), None)
        return {
            **_summary(claim),
            "occurred_at": claim.occurred_at,
            "location_text": claim.location_text,
            "latitude": claim.latitude,
            "longitude": claim.longitude,
            "description": claim.description,
            "has_injuries": claim.has_injuries,
            "third_party_involved": claim.third_party_involved,
            "third_party_plate": third.vehicle_plate if third else None,
            "police_report_available": claim.police_report_available,
            "vehicle_drivable": claim.vehicle_drivable,
            "submitted_at": claim.submitted_at,
            "csat_score": claim.csat_score,
            "anonymized_at": claim.anonymized_at,
            "attachments": [
                {
                    "id": a.id,
                    "kind": a.kind.value,
                    "mime_type": a.mime_type,
                    "reading": (a.metadata_json or {}).get("certificate")
                    or (a.metadata_json or {}).get("report"),
                }
                for a in claim.attachments
            ],
            "decisions": [
                _decision(d) for d in sorted(claim.triage_decisions, key=lambda d: d.id)
            ],
            "currency": market.currency,
            "conversation_state": conv.state if conv else None,
            "transcript": [
                {"role": m.role.value, "content": m.content, "created_at": m.created_at}
                for m in (conv.messages if conv else [])
            ],
        }

    @app.get("/audit/verify", response_model=AuditVerification, dependencies=[HandlerDep])
    def audit_verify(session: SessionDep) -> AuditVerification:
        result = verify_chain(session)
        return AuditVerification(
            valid=result.valid, count=result.count, first_broken_seq=result.first_broken_seq
        )

    # --- WhatsApp ------------------------------------------------------------------------

    @app.get("/webhooks/whatsapp", response_class=PlainTextResponse)
    def whatsapp_verify(
        request: Request,
        mode: Annotated[str | None, Query(alias="hub.mode")] = None,
        token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
        challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
    ) -> str:
        expected = request.app.state.settings.whatsapp_verify_token
        if (
            mode != "subscribe"
            or expected is None
            or token != expected.get_secret_value()
            or not challenge
        ):
            raise HTTPException(403, "Vérification refusée.")
        return challenge

    @app.post("/webhooks/whatsapp")
    async def whatsapp_webhook(
        request: Request, background: BackgroundTasks
    ) -> dict[str, Any]:
        secret = request.app.state.settings.whatsapp_app_secret
        if secret is None:
            raise HTTPException(503, "Webhook WhatsApp non configuré.")
        body = await request.body()
        if not verify_signature(
            secret.get_secret_value(), body, request.headers.get("x-hub-signature-256")
        ):
            raise HTTPException(401, "Signature invalide.")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "JSON invalide.") from exc
        messages = parse_webhook(payload) if isinstance(payload, dict) else []
        if messages:
            background.add_task(process_whatsapp, request.app, messages)
        return {"received": len(messages)}

    # --- SMS / USSD ----------------------------------------------------------------------

    async def _signed_json(request: Request) -> dict[str, Any]:
        """Webhooks de la passerelle SMS/USSD : HMAC-SHA256 du corps avec le secret partagé."""
        secret = request.app.state.settings.sms_webhook_secret
        if secret is None:
            raise HTTPException(503, "Webhook SMS/USSD non configuré.")
        body = await request.body()
        if not verify_signature(
            secret.get_secret_value(), body, request.headers.get("x-claimpilot-signature")
        ):
            raise HTTPException(401, "Signature invalide.")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "JSON invalide.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, "Objet JSON attendu.")
        return payload

    @app.post("/webhooks/sms", response_model=SmsReplyOut)
    async def sms_webhook(request: Request) -> SmsReplyOut:
        body = SmsIn.model_validate(await _signed_json(request))
        return await run_in_threadpool(_process_sms, request.app, body)

    @app.post("/webhooks/ussd", response_class=PlainTextResponse)
    async def ussd_webhook(request: Request) -> str:
        body = UssdIn.model_validate(await _signed_json(request))
        return await run_in_threadpool(_process_ussd, request.app, body)

    @app.get("/sms", response_model=list[SmsOut], dependencies=[HandlerDep])
    def list_sms(
        session: SessionDep, phone: Annotated[str | None, Query(max_length=32)] = None
    ) -> list[SmsMessage]:
        query = select(SmsMessage).order_by(SmsMessage.id.desc()).limit(200)
        if phone:
            query = query.where(SmsMessage.phone == phone)
        return list(session.scalars(query))

    @app.post("/admin/sms/reminders")
    def sms_reminders(request: Request, session: SessionDep, _admin: AdminDep) -> dict[str, int]:
        settings: Settings = request.app.state.settings
        sent = build_sms(request.app, session).send_reminders(
            timedelta(hours=settings.sms_reminder_after_hours)
        )
        return {"sent": sent}

    # --- démo ----------------------------------------------------------------------------

    @app.post("/dev/sms", response_model=SmsReplyOut, dependencies=[HandlerDep])
    def dev_sms(body: SmsIn, request: Request) -> SmsReplyOut:
        if not request.app.state.settings.dev_chat_enabled:
            raise HTTPException(404, "Not Found")
        return _process_sms(request.app, body)

    @app.post("/dev/ussd", dependencies=[HandlerDep])
    def dev_ussd(body: UssdIn, request: Request) -> dict[str, str]:
        if not request.app.state.settings.dev_chat_enabled:
            raise HTTPException(404, "Not Found")
        return {"reply": _process_ussd(request.app, body)}

    @app.post("/dev/chat", response_model=DevChatOut, dependencies=[HandlerDep])
    def dev_chat(body: DevChatIn, request: Request, session: SessionDep) -> DevChatOut:
        if not request.app.state.settings.dev_chat_enabled:
            raise HTTPException(404, "Not Found")
        result = build_engine(request.app, session).handle(
            InboundMessage(
                channel=Channel.WEB,
                sender_id=f"dev:{body.user}",
                text=body.text,
                sender_phone=body.phone,
                latitude=body.latitude,
                longitude=body.longitude,
            )
        )
        return DevChatOut(replies=result.replies, state=result.state, claim_id=result.claim_id)
