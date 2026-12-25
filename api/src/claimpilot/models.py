"""Modèle de données ClaimPilot (indépendant du marché).

Les montants sont stockés en unités mineures entières (`*_minor`) avec leur devise :
le XOF n'a pas de sous-unité (1 FCFA = 1), l'EUR en a (1 € = 100).
"""

import enum
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import Mapped, mapped_column, relationship

from claimpilot.db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class PolicyStatus(enum.StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class Channel(enum.StrEnum):
    WHATSAPP = "whatsapp"
    SMS = "sms"
    USSD = "ussd"
    VOICE = "voice"
    WEB = "web"


class ClaimStatus(enum.StrEnum):
    DRAFT = "draft"
    COLLECTING = "collecting"
    SUBMITTED = "submitted"
    TRIAGED = "triaged"
    ESCALATED = "escalated"
    CLOSED = "closed"


class TriageCategory(enum.StrEnum):
    SIMPLE = "simple"
    COMPLEX = "complex"
    PRIORITY = "priority"
    POTENTIAL_FRAUD = "potential_fraud"


class LossType(enum.StrEnum):
    COLLISION = "collision"  # accident avec un véhicule, un piéton ou un obstacle
    THEFT = "theft"
    FIRE = "fire"
    GLASS = "glass"  # bris de glace (pare-brise, vitres)
    VANDALISM = "vandalism"
    NATURAL = "natural"  # inondation, chute d'arbre, tempête
    OTHER = "other"


class Severity(enum.StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PartyRole(enum.StrEnum):
    INSURED = "insured"
    DRIVER = "driver"
    THIRD_PARTY = "third_party"
    WITNESS = "witness"
    VICTIM = "victim"


class AttachmentKind(enum.StrEnum):
    PHOTO = "photo"
    VIDEO = "video"
    VOICE_NOTE = "voice_note"
    INSURANCE_CERTIFICATE = "insurance_certificate"  # attestation d'assurance
    POLICE_REPORT = "police_report"  # PV police / gendarmerie
    ACCIDENT_REPORT = "accident_report"  # constat amiable
    OTHER = "other"


class MessageRole(enum.StrEnum):
    USER = "user"
    AGENT = "agent"
    HUMAN_HANDLER = "human_handler"
    SYSTEM = "system"


class DecidedBy(enum.StrEnum):
    AI = "ai"
    RULES = "rules"
    HUMAN = "human"


class UserRole(enum.StrEnum):
    HANDLER = "handler"  # gestionnaire : file, revue, re-triage
    ADMIN = "admin"  # + comptes, import des contrats, indicateurs


class SmsDirection(enum.StrEnum):
    OUTBOUND = "outbound"
    INBOUND = "inbound"


class SmsStatus(enum.StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    RECEIVED = "received"


class User(Base):
    """Compte nominatif d'un gestionnaire du back-office."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(254), unique=True)  # en minuscules
    full_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[UserRole] = mapped_column(Enum(UserRole, native_enum=False))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    """Session de connexion : seul le hash du jeton est stocké."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()


class AppSetting(Base):
    """Réglage modifiable depuis le back-office (ex. interrupteur du pilote)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_by: Mapped[str] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SmsMessage(Base):
    """Trace de chaque SMS envoyé ou reçu (accusés, relances, canal SMS)."""

    __tablename__ = "sms_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    direction: Mapped[SmsDirection] = mapped_column(Enum(SmsDirection, native_enum=False))
    phone: Mapped[str] = mapped_column(String(32), index=True)  # E.164
    text: Mapped[str] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(String(32))  # ack, reminder, reply, inbound
    status: Mapped[SmsStatus] = mapped_column(Enum(SmsStatus, native_enum=False))
    provider: Mapped[str] = mapped_column(String(50))
    provider_message_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    error: Mapped[str | None] = mapped_column(String(500))
    claim_id: Mapped[str | None] = mapped_column(ForeignKey("claims.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Policy(Base):
    __tablename__ = "policies"
    __table_args__ = (UniqueConstraint("market_code", "policy_number"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    market_code: Mapped[str] = mapped_column(String(32), index=True)
    policy_number: Mapped[str] = mapped_column(String(64))
    product_code: Mapped[str] = mapped_column(String(64))
    holder_name: Mapped[str] = mapped_column(String(200))
    holder_phone: Mapped[str] = mapped_column(String(32), index=True)  # format E.164
    vehicle_plate: Mapped[str | None] = mapped_column(String(32), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[PolicyStatus] = mapped_column(Enum(PolicyStatus, native_enum=False))

    coverages: Mapped[list["Coverage"]] = relationship(
        back_populates="policy", cascade="all, delete-orphan"
    )


class Coverage(Base):
    __tablename__ = "coverages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    policy_id: Mapped[str] = mapped_column(ForeignKey("policies.id"), index=True)
    guarantee_code: Mapped[str] = mapped_column(String(64))
    sum_insured_minor: Mapped[int | None] = mapped_column(Integer)
    deductible_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3))

    policy: Mapped[Policy] = relationship(back_populates="coverages")


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    market_code: Mapped[str] = mapped_column(String(32), index=True)
    claim_number: Mapped[str | None] = mapped_column(String(64), unique=True)
    policy_id: Mapped[str | None] = mapped_column(ForeignKey("policies.id"), index=True)
    # Numéro de police tel que confirmé par l'assuré (la police vit dans le SI de l'assureur).
    policy_number: Mapped[str | None] = mapped_column(String(64), index=True)
    channel: Mapped[Channel] = mapped_column(Enum(Channel, native_enum=False))
    status: Mapped[ClaimStatus] = mapped_column(
        Enum(ClaimStatus, native_enum=False), default=ClaimStatus.DRAFT
    )
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    location_text: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    description: Mapped[str | None] = mapped_column(Text)
    has_injuries: Mapped[bool | None] = mapped_column(Boolean)
    third_party_involved: Mapped[bool | None] = mapped_column(Boolean)
    police_report_available: Mapped[bool | None] = mapped_column(Boolean)  # PV ou constat
    vehicle_drivable: Mapped[bool | None] = mapped_column(Boolean)
    foreign_vehicle: Mapped[bool | None] = mapped_column(Boolean)  # ex. carte brune CEDEAO
    loss_type: Mapped[LossType | None] = mapped_column(Enum(LossType, native_enum=False))
    # Estimation des dégâts du véhicule assuré (analyse des photos), en unités mineures.
    estimated_amount_minor: Mapped[int | None] = mapped_column(Integer)
    # Validation humaine (file des gestionnaires).
    reviewed_by: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Signaux pour le gestionnaire : "time_unknown", "possibly_late_declaration", ...
    flags: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Satisfaction de l'assuré (1 à 5), demandée après la déclaration.
    csat_score: Mapped[int | None] = mapped_column(Integer)
    csat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Données personnelles effacées (droit à l'effacement ou fin de conservation).
    anonymized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    parties: Mapped[list["Party"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )
    attachments: Mapped[list["Attachment"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )
    triage_decisions: Mapped[list["TriageDecision"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )


class Party(Base):
    __tablename__ = "parties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id"), index=True)
    role: Mapped[PartyRole] = mapped_column(Enum(PartyRole, native_enum=False))
    full_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32))
    vehicle_plate: Mapped[str | None] = mapped_column(String(32))
    insurer_name: Mapped[str | None] = mapped_column(String(200))
    injured: Mapped[bool | None] = mapped_column(Boolean)

    claim: Mapped[Claim] = relationship(back_populates="parties")


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id"), index=True)
    kind: Mapped[AttachmentKind] = mapped_column(Enum(AttachmentKind, native_enum=False))
    storage_key: Mapped[str] = mapped_column(String(500))  # clé objet S3/MinIO
    mime_type: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))  # détection de doublons
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # EXIF, géoloc, etc.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    claim: Mapped[Claim] = relationship(back_populates="attachments")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    claim_id: Mapped[str | None] = mapped_column(ForeignKey("claims.id"), index=True)
    channel: Mapped[Channel] = mapped_column(Enum(Channel, native_enum=False))
    external_id: Mapped[str | None] = mapped_column(String(200), index=True)  # ex. wa_id WhatsApp
    user_phone: Mapped[str | None] = mapped_column(String(32))  # E.164, si connu du canal
    locale: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(64), default="greeting")  # état machine FNOL
    pending_field: Mapped[str | None] = mapped_column(String(64))  # question en attente
    # Mémoire de travail de la machine à états (tentatives, champs ignorés, police candidate...).
    memory: Mapped[dict[str, Any]] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.id"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[MessageRole] = mapped_column(Enum(MessageRole, native_enum=False))
    content: Mapped[str] = mapped_column(Text)
    # Identifiant côté canal (ex. wamid WhatsApp) : évite de traiter deux fois un renvoi.
    external_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TriageDecision(Base):
    __tablename__ = "triage_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id"), index=True)
    category: Mapped[TriageCategory] = mapped_column(Enum(TriageCategory, native_enum=False))
    severity: Mapped[Severity] = mapped_column(Enum(Severity, native_enum=False))
    fraud_score: Mapped[float] = mapped_column(Float, default=0.0)
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    decided_by: Mapped[DecidedBy] = mapped_column(Enum(DecidedBy, native_enum=False))
    model_version: Mapped[str | None] = mapped_column(String(100))
    # Résultat du moteur de couverture (statut, garanties, franchises, motifs).
    coverage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Signaux de fraude / incohérence : [{"code", "weight", "detail"}].
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    estimated_amount_minor: Mapped[int | None] = mapped_column(Integer)
    payable_minor: Mapped[int | None] = mapped_column(Integer)  # après franchise et plafond
    note: Mapped[str | None] = mapped_column(Text)  # commentaire du gestionnaire
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    claim: Mapped[Claim] = relationship(back_populates="triage_decisions")


class AuditEvent(Base):
    """Journal d'audit en ajout seul, chaîné par hash (voir claimpilot.audit)."""

    __tablename__ = "audit_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(100))  # "agent", "rules", "user:<id>", "api"
    action: Mapped[str] = mapped_column(String(100))  # ex. "policy.lookup"
    entity_type: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[str | None] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
