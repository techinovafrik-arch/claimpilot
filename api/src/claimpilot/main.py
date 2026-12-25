"""Application FastAPI ClaimPilot.

Lancement : uvicorn claimpilot.main:create_app --factory --reload
"""

import hmac
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import anthropic
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from claimpilot import __version__
from claimpilot.audit import append_event, mask_phone, verify_chain
from claimpilot.channels.base import InboundMessage, NullTranscriber, Transcriber
from claimpilot.channels.whatsapp import (
    CloudApiClient,
    WhatsAppClient,
    WhatsAppInbound,
    parse_webhook,
    to_inbound,
    verify_signature,
)
from claimpilot.connectors.policy_source import MockPolicySource, PolicyRecord, PolicySource
from claimpilot.core.extraction import ClaudeExtractor, Extractor, RuleBasedExtractor
from claimpilot.core.fnol import FnolEngine
from claimpilot.core.review import ReviewAction, ReviewError, latest_decision, review
from claimpilot.core.triage import TriageService
from claimpilot.core.vision import ClaudeVision, NullVision, Vision
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.markets.base import (
    MarketConfig,
    check_hosting,
    list_market_codes,
    load_market,
)
from claimpilot.models import (
    Channel,
    Claim,
    ClaimStatus,
    Conversation,
    PartyRole,
    TriageCategory,
    TriageDecision,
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


def build_vision(settings: Settings) -> Vision:
    if settings.vision == "none":
        return NullVision()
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
        # create_all en attendant Alembic (à introduire avant le premier déploiement).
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
    app.state.policy_source = MockPolicySource.from_market(market)
    app.state.extractor = build_extractor(settings)
    app.state.vision = build_vision(settings)
    app.state.storage = LocalFileStorage(settings.storage_dir)
    app.state.transcriber = NullTranscriber()
    app.state.whatsapp_client = build_whatsapp_client(settings)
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
    )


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


def require_handler(
    request: Request,
    x_handler_key: Annotated[str | None, Header(max_length=200)] = None,
) -> None:
    """Routes du back-office (lecture des dossiers, revue, chat de démo).

    Avec une clé configurée : en-tête X-Handler-Key obligatoire. Sans clé : seulement en
    local-dev ET pour une connexion directe depuis ce poste — une requête passée par un
    tunnel ou un proxy (en-têtes de transfert, adresse non locale) est refusée.
    Authentification nominative des gestionnaires : Phase 3.
    """
    settings: Settings = request.app.state.settings
    expected = settings.handler_api_key
    if expected is None:
        if settings.hosting_region != LOCAL_DEV_REGION:
            raise HTTPException(503, "Accès gestionnaire non configuré.")
        if not _is_direct_local(request):
            raise HTTPException(401, "Clé gestionnaire requise hors de ce poste.")
        return
    if x_handler_key is None or not hmac.compare_digest(
        x_handler_key.encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(401, "Clé gestionnaire invalide.")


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


class ReviewIn(BaseModel):
    handler: str = Field(min_length=1, max_length=100)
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
            # La file ne montre que les dossiers déclarés (pas les conversations en cours).
            claims = sorted((c for c in claims if c.submitted_at is not None), key=_queue_key)
        return [_summary(c) for c in claims[:100]]

    @app.post("/claims/{claim_id}/review", response_model=DecisionOut, dependencies=[HandlerDep])
    def review_claim(
        claim_id: str, body: ReviewIn, request: Request, session: SessionDep
    ) -> dict[str, Any]:
        claim = session.get(Claim, claim_id)
        if claim is None:
            raise HTTPException(404, "Sinistre introuvable.")
        try:
            decision = review(
                session,
                claim,
                handler=body.handler,
                action=body.action,
                category=body.category,
                note=body.note,
                now=request.app.state.now(),
            )
        except ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc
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

    # --- démo ----------------------------------------------------------------------------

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
