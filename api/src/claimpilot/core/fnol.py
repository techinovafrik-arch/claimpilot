"""Machine à états de la déclaration de sinistre (FNOL).

Déterministe : le modèle ne fait qu'extraire des faits ; l'ordre des questions, les
relances, l'escalade et la clôture sont décidés ici. Chaque étape est rejouable
(l'état vit en base), ce qui permet de reprendre une conversation après une coupure.

Étapes : accueil → identification du contrat → confirmation → récit → questions sur ce
qui manque → pièces jointes → récapitulatif → envoi. « conseiller » à tout moment → humain.
"""

import enum
import hashlib
import mimetypes
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claimpilot.audit import append_event
from claimpilot.channels.base import InboundMedia, InboundMessage, MediaKind, Transcriber
from claimpilot.connectors.policy_source import PolicyRecord, PolicySource
from claimpilot.core import texts
from claimpilot.core.coverage import CoverageStatus
from claimpilot.core.extraction import (
    ExtractionContext,
    Extractor,
    loss_type_from_menu,
    loss_type_from_text,
    normalize_text,
)
from claimpilot.core.facts import ClaimFacts
from claimpilot.markets.base import MarketConfig, normalize_phone, normalize_plate
from claimpilot.models import (
    Attachment,
    AttachmentKind,
    Channel,
    Claim,
    ClaimStatus,
    Conversation,
    LossType,
    Message,
    MessageRole,
    Party,
    PartyRole,
    TriageCategory,
)
from claimpilot.storage import Storage

if TYPE_CHECKING:
    from claimpilot.core.triage import TriageService


class FnolState(enum.StrEnum):
    GREETING = "greeting"
    IDENTIFY = "identify"
    CONFIRM_POLICY = "confirm_policy"
    DESCRIBE = "describe"
    QUESTIONS = "questions"
    ATTACHMENTS = "attachments"
    SUMMARY = "summary"
    SUBMITTED = "submitted"
    HANDOFF = "handoff"


# Ordre des questions ; une question n'est posée que si l'information manque encore.
QUESTION_SEQUENCE = [
    "occurred_date",
    "location_text",
    "has_injuries",
    "third_party_involved",
    "third_party_plate",
    "police_report",
    "vehicle_drivable",
    "loss_type",  # posée seulement si le récit ne permet pas de la déduire
]
BOOLEAN_FIELDS = {
    "has_injuries": "has_injuries",
    "third_party_involved": "third_party_involved",
    "police_report": "police_report_available",
    "vehicle_drivable": "vehicle_drivable",
    "foreign_vehicle": "foreign_vehicle",
}
# « Je ne sais pas » sous ses formes courantes (texte normalisé, sans accents).
_UNKNOWN_RE = re.compile(
    r"\b(ne (la |le )?(sais|connais|connait|connaissons) pas|sais pas|connais pas|inconnu\w*"
    r"|pas vu|pas pu (la |le )?(voir|noter|relever)|aucune idee|il a fui|pris la fuite"
    r"|en fuite)\b"
)
MAX_IDENTIFY_ATTEMPTS = 3
MAX_FIELD_RETRIES = 2


@dataclass(frozen=True)
class EngineResult:
    replies: list[str]
    conversation_id: str
    claim_id: str | None
    state: str


class FnolEngine:
    def __init__(
        self,
        session: Session,
        *,
        market: MarketConfig,
        policy_source: PolicySource,
        extractor: Extractor,
        storage: Storage,
        transcriber: Transcriber,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        triage: "TriageService | None" = None,
        on_submitted: Callable[[Claim, Conversation], object] | None = None,
        fast_track: Callable[[], bool] | None = None,
    ) -> None:
        self._s = session
        self._triage = triage
        self._on_submitted = on_submitted  # ex. accusé de réception par SMS
        self._fast_track = fast_track  # interrupteur du pilote (lu à chaque déclaration)
        self._market = market
        self._policies = policy_source
        self._extractor = extractor
        self._storage = storage
        self._transcriber = transcriber
        self._now = now
        self._tz = ZoneInfo(market.timezone)

    # --- point d'entrée -----------------------------------------------------------------

    def handle(self, msg: InboundMessage) -> EngineResult:
        if msg.external_message_id:
            seen = self._s.scalars(
                select(Message).where(Message.external_id == msg.external_message_id)
            ).first()
            if seen is not None:  # renvoi du même message par le canal : déjà traité
                conv = self._s.get(Conversation, seen.conversation_id)
                assert conv is not None
                return EngineResult([], conv.id, conv.claim_id, conv.state)

        text = (msg.text or "").strip()
        conv = self._latest_conversation(msg)
        if conv is None or (
            conv.state == FnolState.SUBMITTED
            and any(w in normalize_text(text) for w in texts.NEW_CLAIM_WORDS)
        ):
            conv = self._start(msg)
        claim = self._s.get(Claim, conv.claim_id) if conv.claim_id else None
        assert claim is not None
        self._log(conv, MessageRole.USER, self._describe_inbound(msg), msg.external_message_id)

        replies: list[str] = []
        if msg.latitude is not None and msg.longitude is not None:
            self._apply_location(conv, claim, msg)

        voice = [m for m in msg.media if m.kind == MediaKind.AUDIO]
        if voice and not text:
            first = voice[0]
            transcript = self._transcriber.transcribe(first.data, first.mime_type, conv.locale)
            if transcript:
                text = transcript.strip()
            elif len(voice) == len(msg.media) and msg.latitude is None:
                replies.append(texts.VOICE_UNSUPPORTED)
                return self._finish(conv, claim, replies)

        if text and self._market.wants_handoff(text) and conv.state != FnolState.HANDOFF:
            replies += self._handoff(conv, claim)
        else:
            replies += self._dispatch(conv, claim, text, msg)
        return self._finish(conv, claim, replies)

    def start_prefilled(
        self,
        msg: InboundMessage,
        *,
        source: str,
        loss_type: LossType | None = None,
        has_injuries: bool | None = None,
        vehicle_drivable: bool | None = None,
    ) -> EngineResult:
        """Nouvelle déclaration dont quelques réponses sont déjà connues (ex. menu USSD).

        Les questions correspondantes sont sautées ; la conversation reprend à l'accueil
        (mention d'information, identification du contrat) sur le canal de `msg`.
        """
        conv = self._start(msg)
        claim = self._s.get(Claim, conv.claim_id)
        assert claim is not None
        prefilled = {
            "loss_type": loss_type,
            "has_injuries": has_injuries,
            "vehicle_drivable": vehicle_drivable,
        }
        fields = sorted(k for k, v in prefilled.items() if v is not None)
        for key in fields:
            setattr(claim, key, prefilled[key])
        conv.memory["prefill_source"] = source
        self._log(conv, MessageRole.USER, f"[{source}] " + ", ".join(fields), None)
        append_event(
            self._s,
            actor="agent",
            action="claim.facts_updated",
            entity_type="claim",
            entity_id=claim.id,
            payload={"fields": fields, "source": source},
        )
        replies = self._dispatch(conv, claim, "", msg)
        return self._finish(conv, claim, replies)

    def _finish(self, conv: Conversation, claim: Claim, replies: list[str]) -> EngineResult:
        for reply in replies:
            self._log(conv, MessageRole.AGENT, reply)
        self._s.flush()
        return EngineResult(replies, conv.id, claim.id, conv.state)

    def _dispatch(
        self, conv: Conversation, claim: Claim, text: str, msg: InboundMessage
    ) -> list[str]:
        images = [m for m in msg.media if m.kind in (MediaKind.IMAGE, MediaKind.DOCUMENT)]
        state = FnolState(conv.state)
        location_only = not text and not images and msg.latitude is not None

        if state == FnolState.GREETING:
            return self._greet(conv, claim, text, images)
        if state == FnolState.IDENTIFY:
            return self._identify(conv, claim, text, images)
        if state == FnolState.HANDOFF:
            self._store_all(claim, images)
            return [texts.HANDOFF_WAIT]
        if state == FnolState.SUBMITTED:
            csat = re.fullmatch(r"\s*([1-5])\s*(?:/\s*5)?\s*", text) if text else None
            if csat and conv.memory.get("csat_asked") and claim.csat_score is None:
                return self._record_csat(claim, int(csat.group(1)))
            if images:
                self._store_all(claim, images)
                if self._triage is not None:
                    self._triage.run(claim)  # nouvelle pièce : le dossier est réévalué
                return [texts.ATTACHMENT_ADDED.format(number=claim.claim_number)]
            return [texts.ALREADY_SUBMITTED.format(number=claim.claim_number)]

        # Dans les autres étapes, une photo envoyée est toujours conservée.
        stored = self._store_all(claim, images)
        if state == FnolState.ATTACHMENTS:
            return self._attachments(conv, claim, text, stored)
        if location_only and state == FnolState.QUESTIONS:
            return self._next_step(conv, claim)
        if not text:
            if stored:
                return [texts.PHOTO_RECEIVED.format(count=self._attachment_count(claim))]
            return [self._current_prompt(conv)]
        if state == FnolState.CONFIRM_POLICY:
            return self._confirm_policy(conv, claim, text)
        if state == FnolState.DESCRIBE:
            return self._describe(conv, claim, text)
        if state == FnolState.QUESTIONS:
            return self._answer(conv, claim, text)
        if state == FnolState.SUMMARY:
            return self._summary_reply(conv, claim, text)
        raise AssertionError(f"état inconnu : {state}")

    # --- étapes -------------------------------------------------------------------------

    def _greet(
        self, conv: Conversation, claim: Claim, text: str, images: list[InboundMedia]
    ) -> list[str]:
        replies = [self._market.notice(conv.locale)]
        candidates = self._read_certificates(claim, images)
        if text:
            facts = self._extract(text, None)
            self._merge(conv, claim, facts, overwrite=False)
            candidates = candidates or self._lookup(facts, text)
        if not candidates and conv.user_phone:
            candidates = self._policies.find_by_phone(conv.user_phone)
        replies += self._maybe_emergency(conv, claim)
        return replies + self._propose(conv, candidates)

    def _identify(
        self, conv: Conversation, claim: Claim, text: str, images: list[InboundMedia]
    ) -> list[str]:
        candidates = self._read_certificates(claim, images)
        if not candidates and text:
            candidates = self._lookup(self._extract(text, "identify"), text)
        if candidates:
            return self._propose(conv, candidates)

        attempts = int(conv.memory.get("identify_attempts", 0)) + 1
        conv.memory["identify_attempts"] = attempts
        if attempts >= MAX_IDENTIFY_ATTEMPTS:
            self._flag(claim, "policy_not_identified")
            return [texts.POLICY_GIVE_UP, *self._after_identification(conv, claim)]
        return [texts.POLICY_NOT_FOUND]

    def _read_certificates(
        self, claim: Claim, images: list[InboundMedia]
    ) -> list[PolicyRecord]:
        """Stocke les images reçues comme attestations et tente d'y lire le contrat."""
        candidates: list[PolicyRecord] = []
        for media in images:
            self._store(claim, media, AttachmentKind.INSURANCE_CERTIFICATE)
            if not candidates and media.kind == MediaKind.IMAGE:
                facts = self._extractor.read_certificate(media.data, media.mime_type)
                candidates = self._lookup(facts, "")
        return candidates

    def _propose(self, conv: Conversation, candidates: list[PolicyRecord]) -> list[str]:
        if len(candidates) == 1:
            record = candidates[0]
            conv.memory["candidate"] = record.policy_number
            conv.state = FnolState.CONFIRM_POLICY
            return [
                texts.CONFIRM_POLICY.format(
                    policy=record.policy_number, plate=record.vehicle_plate or "—"
                )
            ]
        conv.state = FnolState.IDENTIFY
        if len(candidates) > 1:
            plates = ", ".join(r.vehicle_plate or r.policy_number for r in candidates)
            return [texts.MULTIPLE_POLICIES.format(plates=plates)]
        return [texts.ASK_IDENTIFICATION]

    def _confirm_policy(self, conv: Conversation, claim: Claim, text: str) -> list[str]:
        facts = self._extract(text, "confirm_policy")
        candidate = conv.memory.get("candidate")
        if facts.answer == "yes" and candidate:
            claim.policy_number = str(candidate)
            append_event(
                self._s,
                actor="agent",
                action="claim.policy_confirmed",
                entity_type="claim",
                entity_id=claim.id,
                payload={"policy_number": claim.policy_number},
            )
            return self._after_identification(conv, claim)
        if facts.answer == "no":
            conv.memory.pop("candidate", None)
            conv.state = FnolState.IDENTIFY
            return [texts.ASK_IDENTIFICATION]
        return [texts.NOT_UNDERSTOOD + texts.CONTEXT_QUESTIONS["confirm_policy"]]

    def _after_identification(self, conv: Conversation, claim: Claim) -> list[str]:
        if claim.description:
            return self._next_step(conv, claim)
        conv.state = FnolState.DESCRIBE
        return [texts.ASK_DESCRIPTION]

    def _describe(self, conv: Conversation, claim: Claim, text: str) -> list[str]:
        facts = self._extract(text, "description")
        if facts.description is None:
            facts = facts.model_copy(update={"description": text})
        self._merge(conv, claim, facts, overwrite=False)
        return self._next_step(conv, claim)

    def _answer(self, conv: Conversation, claim: Claim, text: str) -> list[str]:
        field = conv.pending_field
        assert field is not None
        facts = self._extract(text, field)
        resolved, error = self._apply_field(conv, claim, field, facts, text)
        if not resolved:
            retries = dict(conv.memory.get("retries", {}))
            retries[field] = int(retries.get(field, 0)) + 1
            conv.memory["retries"] = retries  # réaffectation : suivi des changements JSON
            if retries[field] >= MAX_FIELD_RETRIES:
                self._skip(conv, field)
                return [texts.SKIP_FIELD, *self._next_step(conv, claim)]
            return [(error or texts.NOT_UNDERSTOOD) + texts.QUESTIONS[field]]
        self._merge(conv, claim, facts, overwrite=False)
        return self._next_step(conv, claim)

    def _next_step(self, conv: Conversation, claim: Claim) -> list[str]:
        replies = self._maybe_emergency(conv, claim)
        skipped = set(conv.memory.get("skipped", []))
        for field in QUESTION_SEQUENCE:
            if field not in skipped and self._is_missing(claim, field):
                conv.state = FnolState.QUESTIONS
                conv.pending_field = field
                return [*replies, texts.QUESTIONS[field]]
        conv.pending_field = None
        conv.state = FnolState.ATTACHMENTS
        return [*replies, texts.ASK_PHOTOS]

    def _attachments(
        self, conv: Conversation, claim: Claim, text: str, stored: int
    ) -> list[str]:
        if stored and not text:
            return [texts.PHOTO_RECEIVED.format(count=self._attachment_count(claim))]
        if text and normalize_text(text) in texts.DONE_WORDS:
            return self._show_summary(conv, claim)
        if text:
            self._merge(conv, claim, self._extract(text, "attachments"), overwrite=False)
        return [texts.PHOTOS_REMINDER]

    def _show_summary(self, conv: Conversation, claim: Claim) -> list[str]:
        conv.state = FnolState.SUMMARY
        summary = texts.render_summary(
            claim,
            self._third_party_plate(claim),
            self._attachment_count(claim),
            self._market.timezone,
        )
        return [summary, texts.CONFIRM_SUMMARY]

    def _summary_reply(self, conv: Conversation, claim: Claim, text: str) -> list[str]:
        facts = self._extract(text, "confirm_summary")
        if facts.answer == "yes" and not facts.found_facts():
            return self._submit(conv, claim)
        updated = self._merge(conv, claim, facts, overwrite=True)
        if not updated:
            return [texts.SUMMARY_NOT_UNDERSTOOD]
        return [texts.CORRECTION_NOTED, *self._show_summary(conv, claim)]

    def _submit(self, conv: Conversation, claim: Claim) -> list[str]:
        now = self._now()
        claim.claim_number = self._next_claim_number(now)
        claim.submitted_at = now
        self._check_policy_in_force(claim)
        escalate = bool(claim.has_injuries) and self._market.escalation.always_on_injury
        claim.status = ClaimStatus.ESCALATED if escalate else ClaimStatus.SUBMITTED
        if escalate:
            self._flag(claim, "injury")
        conv.state = FnolState.SUBMITTED
        append_event(
            self._s,
            actor="agent",
            action="claim.submitted",
            entity_type="claim",
            entity_id=claim.id,
            payload={
                "claim_number": claim.claim_number,
                "status": claim.status.value,
                "flags": list(claim.flags),
            },
        )
        if self._triage is not None:
            self._triage.run(claim)  # la catégorie n'est pas communiquée à l'assuré
        if self._on_submitted is not None:
            self._on_submitted(claim, conv)
        replies = [texts.SUBMITTED.format(number=claim.claim_number)]
        if escalate:
            replies.append(texts.SUBMITTED_PRIORITY)
            return replies  # pas de question de satisfaction quand il y a des blessés
        next_steps = self._fast_track_steps(conv, claim)
        if next_steps:
            replies.append(next_steps)
        conv.memory["csat_asked"] = True
        replies.append(texts.CSAT_QUESTION)
        return replies

    def _fast_track_steps(self, conv: Conversation, claim: Claim) -> str | None:
        """Voie rapide : seulement si l'interrupteur est allumé, le dossier « simple »
        (dernière décision) et couvert. Aucun montant n'est communiqué."""
        if self._fast_track is None or not self._fast_track():
            return None
        decision = max(claim.triage_decisions, key=lambda d: d.id or 0, default=None)
        if decision is None or decision.category != TriageCategory.SIMPLE:
            return None
        if (decision.coverage or {}).get("status") != CoverageStatus.COVERED.value:
            return None
        steps = self._market.next_steps(claim.loss_type, conv.locale)
        if steps is None:
            return None
        self._flag(claim, "fast_track")
        append_event(
            self._s,
            actor="rules",
            action="claim.fast_tracked",
            entity_type="claim",
            entity_id=claim.id,
            payload={"loss_type": claim.loss_type.value if claim.loss_type else None},
        )
        return steps

    def _record_csat(self, claim: Claim, score: int) -> list[str]:
        claim.csat_score = score
        claim.csat_at = self._now()
        append_event(
            self._s,
            actor="agent",
            action="claim.csat_recorded",
            entity_type="claim",
            entity_id=claim.id,
            payload={"score": score},
        )
        return [texts.CSAT_THANKS]

    def _handoff(self, conv: Conversation, claim: Claim) -> list[str]:
        conv.state = FnolState.HANDOFF
        conv.pending_field = None
        if claim.status != ClaimStatus.SUBMITTED:
            claim.status = ClaimStatus.ESCALATED
        self._flag(claim, "handoff_requested")
        append_event(
            self._s,
            actor="agent",
            action="claim.handoff_requested",
            entity_type="claim",
            entity_id=claim.id,
            payload={"from_state": conv.memory.get("last_state")},
        )
        return [texts.HANDOFF]

    # --- faits --------------------------------------------------------------------------

    def _extract(self, text: str, question_key: str | None) -> ClaimFacts:
        question = None
        if question_key:
            question = texts.QUESTIONS.get(question_key) or texts.CONTEXT_QUESTIONS.get(
                question_key
            )
        ctx = ExtractionContext(
            today=self._today(), timezone=self._market.timezone, pending_question=question
        )
        return self._extractor.extract(text, ctx)

    def _apply_field(
        self, conv: Conversation, claim: Claim, field: str, facts: ClaimFacts, text: str
    ) -> tuple[bool, str | None]:
        """Applique la réponse à la question `field`. Renvoie (résolu, message d'erreur)."""
        if field == "occurred_date":
            if facts.occurred_date is None:
                return False, None
            if facts.occurred_date > self._today():
                return False, texts.FUTURE_DATE
            self._set_occurred(claim, facts.occurred_date, facts.occurred_time)
            return True, None
        if field == "location_text":
            value = facts.location_text or (text if len(text) >= 3 else None)
            if value is None:
                return False, None
            claim.location_text = value[:500]
            return True, None
        if field == "third_party_plate":
            plate = facts.third_party_plate or facts.vehicle_plate
            if plate:
                self._set_third_party_plate(claim, plate)
                return True, None
            if facts.answer == "no" or _UNKNOWN_RE.search(normalize_text(text)):
                self._skip(conv, field)
                return True, None
            return False, None
        if field == "loss_type":
            norm = normalize_text(text)
            loss_type = facts.loss_type or loss_type_from_menu(norm) or loss_type_from_text(norm)
            if loss_type is None:
                return False, None
            claim.loss_type = loss_type
            return True, None
        if field in BOOLEAN_FIELDS:
            answer: bool | None = getattr(facts, field)
            if answer is None and facts.answer is not None:
                answer = facts.answer == "yes"
            if answer is None:
                return False, None
            setattr(claim, BOOLEAN_FIELDS[field], answer)
            return True, None
        raise AssertionError(f"champ inconnu : {field}")

    def _merge(
        self, conv: Conversation, claim: Claim, facts: ClaimFacts, *, overwrite: bool
    ) -> list[str]:
        """Reporte les faits extraits sur le sinistre ; renvoie les champs modifiés."""
        updated: list[str] = []

        def put(attr: str, value: object) -> None:
            if value is None:
                return
            current = getattr(claim, attr)
            if (overwrite or current is None) and current != value:
                setattr(claim, attr, value)
                updated.append(attr)

        if facts.occurred_date and facts.occurred_date <= self._today():
            if overwrite or claim.occurred_at is None:
                self._set_occurred(claim, facts.occurred_date, facts.occurred_time)
                updated.append("occurred_at")
        elif facts.occurred_time and claim.occurred_at and "time_unknown" in claim.flags:
            # L'heure arrive après la date : on la complète.
            day = _as_utc(claim.occurred_at).astimezone(self._tz).date()
            self._set_occurred(claim, day, facts.occurred_time)
            updated.append("occurred_at")
        put("location_text", facts.location_text)
        put("description", facts.description)
        put("loss_type", facts.loss_type)
        for fact_name, attr in BOOLEAN_FIELDS.items():
            put(attr, getattr(facts, fact_name))
        if facts.third_party_plate and (overwrite or self._third_party_plate(claim) is None):
            self._set_third_party_plate(claim, facts.third_party_plate)
            updated.append("third_party_plate")
        if updated:
            append_event(
                self._s,
                actor="agent",
                action="claim.facts_updated",
                entity_type="claim",
                entity_id=claim.id,
                payload={"fields": sorted(set(updated)), "state": conv.state},
            )
        return updated

    def _is_missing(self, claim: Claim, field: str) -> bool:
        if field == "occurred_date":
            return claim.occurred_at is None
        if field == "location_text":
            return claim.location_text is None
        if field == "third_party_plate":
            return bool(claim.third_party_involved) and self._third_party_plate(claim) is None
        if field == "loss_type":
            return claim.loss_type is None
        return getattr(claim, BOOLEAN_FIELDS[field]) is None

    def _set_occurred(self, claim: Claim, day: date, at: time | None) -> None:
        local = datetime.combine(day, at or time(0, 0), tzinfo=self._tz)
        claim.occurred_at = local.astimezone(UTC)
        if at is None:
            self._flag(claim, "time_unknown")
        elif "time_unknown" in claim.flags:
            claim.flags.remove("time_unknown")
        deadline = self._market.regulation.claim_declaration_deadline_working_days
        if _working_days_between(day, self._today()) > deadline:
            self._flag(claim, "possibly_late_declaration")

    def _set_third_party_plate(self, claim: Claim, plate: str) -> None:
        normalized = normalize_plate(plate)[:32]
        party = self._third_party(claim)
        if party is None:
            claim.parties.append(Party(role=PartyRole.THIRD_PARTY, vehicle_plate=normalized))
        else:
            party.vehicle_plate = normalized

    def _third_party(self, claim: Claim) -> Party | None:
        return next((p for p in claim.parties if p.role == PartyRole.THIRD_PARTY), None)

    def _third_party_plate(self, claim: Claim) -> str | None:
        party = self._third_party(claim)
        return party.vehicle_plate if party else None

    def _apply_location(self, conv: Conversation, claim: Claim, msg: InboundMessage) -> None:
        claim.latitude, claim.longitude = msg.latitude, msg.longitude
        if claim.location_text is None:
            label = msg.location_label or f"Position GPS {msg.latitude:.5f}, {msg.longitude:.5f}"
            claim.location_text = label[:500]

    def _maybe_emergency(self, conv: Conversation, claim: Claim) -> list[str]:
        if claim.has_injuries and not conv.memory.get("emergency_sent"):
            conv.memory["emergency_sent"] = True
            return [self._market.emergency(conv.locale)]
        return []

    def _check_policy_in_force(self, claim: Claim) -> None:
        if not claim.policy_number or claim.occurred_at is None:
            return
        record = self._policies.find_by_number(claim.policy_number)
        local_day = _as_utc(claim.occurred_at).astimezone(self._tz).date()
        if record is None or not record.in_force_on(local_day):
            self._flag(claim, "policy_not_in_force_on_loss_date")

    def _lookup(self, facts: ClaimFacts, raw: str) -> list[PolicyRecord]:
        if facts.policy_number:
            found = self._policies.find_by_number(facts.policy_number)
            if found:
                return [found]
        if facts.vehicle_plate:
            by_plate = self._policies.find_by_plate(facts.vehicle_plate)
            if by_plate:
                return by_plate
        if raw and normalize_phone(self._market, raw):
            return self._policies.find_by_phone(raw)
        if raw and len(raw) <= 20:  # l'assuré a peut-être juste tapé la plaque ou le numéro
            found = self._policies.find_by_number(raw)
            return [found] if found else self._policies.find_by_plate(raw)
        return []

    # --- pièces jointes -----------------------------------------------------------------

    def _store_all(self, claim: Claim, media: list[InboundMedia]) -> int:
        for m in media:
            self._store(claim, m, _kind_from_caption(m))
        return len(media)

    def _store(self, claim: Claim, media: InboundMedia, kind: AttachmentKind) -> Attachment:
        ext = mimetypes.guess_extension(media.mime_type.split(";")[0].strip()) or ".bin"
        key = f"{self._market.code}/{claim.id}/{uuid.uuid4().hex}{ext}"
        self._storage.put(key, media.data)
        attachment = Attachment(
            kind=kind,
            storage_key=key,
            mime_type=media.mime_type[:100],
            sha256=hashlib.sha256(media.data).hexdigest(),
            metadata_json={"caption": media.caption} if media.caption else None,
        )
        claim.attachments.append(attachment)
        self._s.flush()
        append_event(
            self._s,
            actor="agent",
            action="attachment.stored",
            entity_type="claim",
            entity_id=claim.id,
            payload={"kind": kind.value, "sha256": attachment.sha256, "bytes": len(media.data)},
        )
        return attachment

    def _attachment_count(self, claim: Claim) -> int:
        return len(claim.attachments)

    # --- conversation -------------------------------------------------------------------

    def _latest_conversation(self, msg: InboundMessage) -> Conversation | None:
        return self._s.scalars(
            select(Conversation)
            .where(Conversation.channel == msg.channel, Conversation.external_id == msg.sender_id)
            .order_by(Conversation.created_at.desc())
            .limit(1)
        ).first()

    def _start(self, msg: InboundMessage) -> Conversation:
        phone_raw = msg.sender_phone or (
            msg.sender_id if msg.channel == Channel.WHATSAPP else None
        )
        phone = normalize_phone(self._market, phone_raw) if phone_raw else None
        claim = Claim(
            market_code=self._market.code,
            channel=msg.channel,
            status=ClaimStatus.COLLECTING,
            flags=[],
        )
        self._s.add(claim)
        self._s.flush()
        conv = Conversation(
            claim_id=claim.id,
            channel=msg.channel,
            external_id=msg.sender_id,
            user_phone=phone,
            locale=self._market.default_locale,
            state=FnolState.GREETING,
            memory={},
        )
        self._s.add(conv)
        self._s.flush()
        append_event(
            self._s,
            actor="agent",
            action="conversation.started",
            entity_type="claim",
            entity_id=claim.id,
            payload={"channel": msg.channel.value, "conversation_id": conv.id},
        )
        return conv

    def _current_prompt(self, conv: Conversation) -> str:
        if conv.state == FnolState.QUESTIONS and conv.pending_field:
            return texts.QUESTIONS[conv.pending_field]
        key = {
            FnolState.CONFIRM_POLICY: "confirm_policy",
            FnolState.DESCRIBE: "description",
            FnolState.SUMMARY: "confirm_summary",
        }.get(FnolState(conv.state), "description")
        return texts.CONTEXT_QUESTIONS[key]

    def _log(
        self, conv: Conversation, role: MessageRole, content: str, external_id: str | None = None
    ) -> None:
        conv.messages.append(Message(role=role, content=content, external_id=external_id))
        conv.memory["last_state"] = conv.state

    @staticmethod
    def _describe_inbound(msg: InboundMessage) -> str:
        parts = [msg.text.strip()] if msg.text and msg.text.strip() else []
        parts += [f"[{m.kind.value}]" for m in msg.media]
        if msg.latitude is not None:
            parts.append("[position]")
        return " ".join(parts) or "[vide]"

    def _skip(self, conv: Conversation, field: str) -> None:
        skipped = list(conv.memory.get("skipped", []))
        if field not in skipped:
            skipped.append(field)
        conv.memory["skipped"] = skipped

    @staticmethod
    def _flag(claim: Claim, flag: str) -> None:
        if flag not in claim.flags:
            claim.flags.append(flag)

    def _today(self) -> date:
        return self._now().astimezone(self._tz).date()

    def _next_claim_number(self, now: datetime) -> str:
        prefix = f"{self._market.country_iso}-{now.astimezone(self._tz).year}-"
        count = self._s.scalar(
            select(func.count()).select_from(Claim).where(Claim.claim_number.like(f"{prefix}%"))
        )
        return f"{prefix}{(count or 0) + 1:06d}"


def _kind_from_caption(media: InboundMedia) -> AttachmentKind:
    caption = normalize_text(media.caption or "")
    if "constat" in caption:
        return AttachmentKind.ACCIDENT_REPORT
    if re.search(r"\b(pv|proces verbal|police|gendarmerie)\b", caption):
        return AttachmentKind.POLICE_REPORT
    if "attestation" in caption or "carte" in caption:
        return AttachmentKind.INSURANCE_CERTIFICATE
    return {
        MediaKind.IMAGE: AttachmentKind.PHOTO,
        MediaKind.VIDEO: AttachmentKind.VIDEO,
        MediaKind.AUDIO: AttachmentKind.VOICE_NOTE,
    }.get(media.kind, AttachmentKind.OTHER)


def _working_days_between(start: date, end: date) -> int:
    """Jours ouvrés (lun.–ven.) écoulés après `start`, jusqu'à `end` inclus."""
    days, current = 0, start
    while current < end:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days += 1
    return days


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
