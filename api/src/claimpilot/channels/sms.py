"""Canal SMS : passerelle interchangeable, accusés de réception et relances.

Aucun fournisseur n'est câblé en dur : `SmsGateway` est l'interface, `SimulatorGateway`
l'implémentation de développement (rien ne part, tout est journalisé). Un adaptateur
réel (agrégateur, API opérateur) n'a qu'à implémenter `send`.

Les textes partent en alphabet GSM-7 : un SMS = 160 caractères, alors qu'un seul
caractère hors GSM-7 (ê, ç, emoji…) fait passer tout le message en UCS-2, 70 caractères
par SMS, donc 2 à 3 fois plus de SMS facturés.
"""

import math
import re
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from claimpilot.audit import append_event, mask_phone
from claimpilot.models import (
    Channel,
    Claim,
    ClaimStatus,
    Conversation,
    SmsDirection,
    SmsMessage,
    SmsStatus,
)

# --- GSM-7 ---------------------------------------------------------------------------------

_GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
_GSM7_EXT = set("^{}\\[~]|€")  # comptent double
_REPLACE = {
    "’": "'", "‘": "'", "«": '"', "»": '"', "“": '"', "”": '"', "–": "-", "—": "-",
    "…": "...", "\u00a0": " ", "\u202f": " ", "•": "-", "·": "-", "ç": "c",
}  # fmt: skip


def to_gsm7(text: str) -> str:
    """Ramène un texte à l'alphabet GSM-7 (accents retirés si besoin, emojis supprimés)."""
    text = re.sub(r"\s*»", '"', re.sub(r"«\s*", '"', text))  # « ok » -> "ok"
    out: list[str] = []
    for ch in text:
        ch = _REPLACE.get(ch, ch)
        if all(c in _GSM7_BASIC or c in _GSM7_EXT for c in ch):
            out.append(ch)
            continue
        if unicodedata.category(ch)[0] in ("S", "C"):  # emojis, symboles, contrôles
            continue
        base = unicodedata.normalize("NFD", ch)[0]
        out.append(base if base in _GSM7_BASIC else "?")
    return re.sub(r" {2,}", " ", "".join(out)).strip()


def sms_segments(text: str) -> int:
    """Nombre de SMS facturés pour un texte GSM-7 (160 car., puis 153 par segment)."""
    length = sum(2 if c in _GSM7_EXT else 1 for c in text)
    return 1 if length <= 160 else math.ceil(length / 153)


# --- passerelles ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SendResult:
    ok: bool
    provider_message_id: str | None = None
    error: str | None = None


class SmsGateway(Protocol):
    name: str

    def send(self, phone: str, text: str, sender_id: str) -> SendResult: ...


class SimulatorGateway:
    """Développement et démo : n'envoie rien, accepte tout."""

    name = "simulator"

    def send(self, phone: str, text: str, sender_id: str) -> SendResult:
        return SendResult(ok=True, provider_message_id=f"sim-{uuid.uuid4().hex[:20]}")


class DisabledGateway:
    name = "disabled"

    def send(self, phone: str, text: str, sender_id: str) -> SendResult:
        return SendResult(ok=False, error="SMS désactivés (CLAIMPILOT_SMS_PROVIDER=disabled)")


def build_gateway(provider: str) -> SmsGateway:
    if provider == "simulator":
        return SimulatorGateway()
    return DisabledGateway()


# --- textes --------------------------------------------------------------------------------

ACK = (
    "ClaimPilot : sinistre {number} bien reçu le {date}. Conservez ce numéro. "
    "Nous ne demandons jamais de code ni de paiement par SMS."
)
REMINDER = (
    "ClaimPilot : votre déclaration de sinistre n'est pas terminée. "
    "Reprenez-la sur {channel} là où vous l'avez laissée."
)
# Suivi : l'assuré est prévenu quand un gestionnaire prend en charge ou clôture son
# dossier. Ni la catégorie de triage, ni le commentaire interne ne sont communiqués.
STATUS_TEXTS = {
    "status_approved": (
        "ClaimPilot : votre dossier {number} est pris en charge par un gestionnaire. "
        "Il vous contactera pour la suite."
    ),
    "status_closed": (
        "ClaimPilot : votre dossier {number} est clôturé. Pour toute question, "
        "contactez votre assureur en citant ce numéro."
    ),
}
_CHANNEL_NAMES = {Channel.WHATSAPP: "WhatsApp"}
_DEFAULT_CHANNEL_NAME = "SMS (répondez à ce message)"

# États de conversation où la déclaration est terminée ou confiée à un humain.
_FINISHED_STATES = {"submitted", "handoff"}
REMINDER_MAX_AGE = timedelta(days=7)  # au-delà, on ne relance plus


# --- service -------------------------------------------------------------------------------


class SmsService:
    def __init__(
        self,
        session: Session,
        gateway: SmsGateway,
        *,
        sender_id: str,
        timezone: str,
        now: Callable[[], datetime],
    ) -> None:
        self._s = session
        self._gw = gateway
        self._sender = sender_id
        self._tz = ZoneInfo(timezone)
        self._now = now

    def send(
        self, phone: str, text: str, *, purpose: str, claim_id: str | None = None
    ) -> SmsMessage:
        body = to_gsm7(text)
        try:
            result = self._gw.send(phone, body, self._sender)
        except Exception as exc:  # une panne passerelle ne doit pas casser la déclaration
            result = SendResult(ok=False, error=f"{type(exc).__name__}: {exc}"[:500])
        msg = SmsMessage(
            direction=SmsDirection.OUTBOUND,
            phone=phone,
            text=body,
            purpose=purpose,
            status=SmsStatus.SENT if result.ok else SmsStatus.FAILED,
            provider=self._gw.name,
            provider_message_id=result.provider_message_id,
            error=result.error,
            claim_id=claim_id,
        )
        self._s.add(msg)
        self._s.flush()
        append_event(
            self._s,
            actor="agent",
            action="sms.sent" if result.ok else "sms.failed",
            entity_type="claim" if claim_id else None,
            entity_id=claim_id,
            payload={
                "to": mask_phone(phone),
                "purpose": purpose,
                "segments": sms_segments(body),
                "provider": self._gw.name,
            },
        )
        return msg

    def record_inbound(
        self, phone: str, text: str, provider_message_id: str | None
    ) -> SmsMessage | None:
        """Trace un SMS reçu ; None si la passerelle renvoie un message déjà reçu."""
        if provider_message_id and self._s.scalars(
            select(SmsMessage).where(SmsMessage.provider_message_id == provider_message_id)
        ).first():
            return None
        msg = SmsMessage(
            direction=SmsDirection.INBOUND,
            phone=phone,
            text=text[:2000],
            purpose="inbound",
            status=SmsStatus.RECEIVED,
            provider=self._gw.name,
            provider_message_id=provider_message_id,
        )
        self._s.add(msg)
        self._s.flush()
        return msg

    def acknowledge(self, claim: Claim, conv: Conversation) -> SmsMessage | None:
        """Accusé de réception officiel après la déclaration (trace écrite pour l'assuré)."""
        if not conv.user_phone or not claim.claim_number:
            return None
        if conv.channel == Channel.SMS:
            return None  # la confirmation est déjà partie par SMS
        submitted = claim.submitted_at or self._now()
        if submitted.tzinfo is None:
            submitted = submitted.replace(tzinfo=UTC)
        local = submitted.astimezone(self._tz)
        text = ACK.format(number=claim.claim_number, date=local.strftime("%d/%m/%Y à %H:%M"))
        return self.send(conv.user_phone, text, purpose="ack", claim_id=claim.id)

    def notify_status(self, claim: Claim, purpose: str) -> SmsMessage | None:
        """SMS de suivi (une seule fois par type) au numéro qui a déclaré le sinistre.

        Par SMS et non par WhatsApp : hors de la fenêtre de 24 h après le dernier message
        de l'assuré, WhatsApp n'accepte que des modèles pré-approuvés par Meta.
        """
        template = STATUS_TEXTS[purpose]
        if not claim.claim_number or claim.anonymized_at is not None:
            return None
        phone = self._s.scalars(
            select(Conversation.user_phone)
            .where(Conversation.claim_id == claim.id, Conversation.user_phone.is_not(None))
            .limit(1)
        ).first()
        if not phone:
            return None
        already = self._s.scalars(
            select(SmsMessage.id).where(
                SmsMessage.claim_id == claim.id, SmsMessage.purpose == purpose
            )
        ).first()
        if already is not None:
            return None
        return self.send(
            phone, template.format(number=claim.claim_number), purpose=purpose, claim_id=claim.id
        )

    def send_reminders(self, after: timedelta) -> int:
        """Relance une fois les déclarations commencées puis abandonnées."""
        now = self._now()
        candidates = self._s.scalars(
            select(Conversation)
            .join(Claim, Claim.id == Conversation.claim_id)
            .where(
                Claim.status == ClaimStatus.COLLECTING,
                Conversation.user_phone.is_not(None),
                Conversation.updated_at <= now - after,
                Conversation.updated_at >= now - REMINDER_MAX_AGE,
            )
        ).all()
        sent = 0
        for conv in candidates:
            if conv.state in _FINISHED_STATES or conv.memory.get("reminded_at"):
                continue
            assert conv.user_phone is not None
            channel = _CHANNEL_NAMES.get(conv.channel, _DEFAULT_CHANNEL_NAME)
            msg = self.send(
                conv.user_phone,
                REMINDER.format(channel=channel),
                purpose="reminder",
                claim_id=conv.claim_id,
            )
            conv.memory["reminded_at"] = now.isoformat()
            sent += msg.status == SmsStatus.SENT
        self._s.flush()
        return sent
