"""Droits des personnes et durée de conservation (loi ivoirienne n° 2013-450, ARTCI).

- `export_subject` : toutes les données liées à un numéro de téléphone (droit d'accès).
- `erase_subject` : anonymisation sur demande (droit à l'effacement), refusée tant
  qu'un dossier déclaré n'est pas clôturé (l'assureur en a besoin pour l'instruire).
- `purge_expired` : anonymisation automatique à l'échéance de conservation du marché
  (déclarations envoyées : `retention_days` ; jamais envoyées : `draft_retention_days`).

« Anonymiser » efface ce qui identifie la personne (récit, lieu, GPS, messages, photos,
téléphones, noms, plaques) et garde le squelette statistique du dossier (numéro, type,
statuts, catégories, montants) pour les indicateurs et la comptabilité de l'assureur.
Le journal d'audit n'est pas modifié : il ne contient que des numéros masqués.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from claimpilot.audit import append_event, mask_phone
from claimpilot.models import (
    Claim,
    ClaimStatus,
    Conversation,
    Party,
    Policy,
    SmsMessage,
)
from claimpilot.storage import Storage

ERASED = "[effacé]"
ERASED_PHONE = "anonymise"
ERASED_KEY = "erased"


class PrivacyError(ValueError):
    pass


@dataclass
class ErasureResult:
    claims: int = 0
    sms: int = 0
    files: int = 0
    claim_numbers: list[str] = field(default_factory=list)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def subject_claims(session: Session, phone: str) -> list[Claim]:
    """Dossiers liés à un numéro : déclarant, titulaire du contrat ou partie déclarée."""
    by_conv = select(Conversation.claim_id).where(Conversation.user_phone == phone)
    by_party = select(Party.claim_id).where(Party.phone == phone)
    by_policy = select(Policy.id).where(Policy.holder_phone == phone)
    return list(
        session.scalars(
            select(Claim)
            .where(
                or_(
                    Claim.id.in_(by_conv),
                    Claim.id.in_(by_party),
                    Claim.policy_id.in_(by_policy),
                )
            )
            .order_by(Claim.created_at)
        )
    )


def export_subject(session: Session, phone: str, *, actor: str) -> dict[str, Any]:
    """Données personnelles d'une personne, dans un format lisible (JSON).

    Les éléments d'évaluation interne (score de fraude, signaux, catégorie de triage)
    ne sont pas inclus : leur communication est à arbitrer avec le juriste de l'assureur.
    """
    policies = session.scalars(select(Policy).where(Policy.holder_phone == phone)).all()
    claims = subject_claims(session, phone)
    sms = session.scalars(
        select(SmsMessage).where(SmsMessage.phone == phone).order_by(SmsMessage.id)
    ).all()
    out: dict[str, Any] = {
        "phone": phone,
        "policies": [
            {
                "policy_number": p.policy_number,
                "holder_name": p.holder_name,
                "vehicle_plate": p.vehicle_plate,
                "start_date": p.start_date.isoformat(),
                "end_date": p.end_date.isoformat(),
                "status": p.status.value,
                "guarantees": [c.guarantee_code for c in p.coverages],
            }
            for p in policies
        ],
        "claims": [_claim_export(session, c) for c in claims],
        "sms": [
            {
                "date": _iso(m.created_at),
                "direction": m.direction.value,
                "text": m.text,
                "claim_id": m.claim_id,
            }
            for m in sms
        ],
    }
    append_event(
        session,
        actor=actor,
        action="privacy.exported",
        entity_type="subject",
        payload={"phone": mask_phone(phone), "claims": len(claims), "sms": len(sms)},
    )
    return out


def _claim_export(session: Session, c: Claim) -> dict[str, Any]:
    convs = session.scalars(select(Conversation).where(Conversation.claim_id == c.id)).all()
    return {
        "claim_number": c.claim_number,
        "status": c.status.value,
        "channel": c.channel.value,
        "policy_number": c.policy_number,
        "occurred_at": _iso(c.occurred_at),
        "location": c.location_text,
        "latitude": c.latitude,
        "longitude": c.longitude,
        "description": c.description,
        "loss_type": c.loss_type.value if c.loss_type else None,
        "has_injuries": c.has_injuries,
        "third_party_involved": c.third_party_involved,
        "vehicle_drivable": c.vehicle_drivable,
        "submitted_at": _iso(c.submitted_at),
        "reviewed_at": _iso(c.reviewed_at),
        "satisfaction": c.csat_score,
        "anonymized_at": _iso(c.anonymized_at),
        "parties": [
            {
                "role": p.role.value,
                "name": p.full_name,
                "phone": p.phone,
                "vehicle_plate": p.vehicle_plate,
                "insurer": p.insurer_name,
                "injured": p.injured,
            }
            for p in c.parties
        ],
        "attachments": [
            {"kind": a.kind.value, "mime_type": a.mime_type, "date": _iso(a.created_at)}
            for a in c.attachments
        ],
        "messages": [
            {"date": _iso(m.created_at), "from": m.role.value, "text": m.content}
            for conv in convs
            for m in conv.messages
        ],
    }


def anonymize_claim(session: Session, claim: Claim, storage: Storage, now: datetime) -> int:
    """Efface les données personnelles d'un dossier ; renvoie le nombre de fichiers supprimés."""
    if claim.anonymized_at is not None:
        return 0
    claim.description = None
    claim.location_text = None
    claim.latitude = None
    claim.longitude = None
    for p in claim.parties:
        p.full_name = None
        p.phone = None
        p.vehicle_plate = None
    files = 0
    for a in claim.attachments:
        if a.storage_key != ERASED_KEY:
            storage.delete(a.storage_key)
            files += 1
        a.storage_key = ERASED_KEY
        a.metadata_json = None
    for conv in session.scalars(select(Conversation).where(Conversation.claim_id == claim.id)):
        conv.user_phone = None
        conv.external_id = None
        conv.memory = {"anonymized": True}
        for m in conv.messages:
            m.content = ERASED
    for sms in session.scalars(select(SmsMessage).where(SmsMessage.claim_id == claim.id)):
        sms.phone = ERASED_PHONE
        sms.text = ERASED
    claim.anonymized_at = now
    if "anonymized" not in claim.flags:
        claim.flags.append("anonymized")
    return files


def erase_subject(
    session: Session,
    phone: str,
    *,
    storage: Storage,
    now: datetime,
    actor: str,
    reason: str,
) -> ErasureResult:
    claims = subject_claims(session, phone)
    open_numbers = [
        c.claim_number or c.id
        for c in claims
        if c.submitted_at is not None
        and c.status != ClaimStatus.CLOSED
        and c.anonymized_at is None
    ]
    if open_numbers:
        raise PrivacyError(
            "Dossier(s) en cours d'instruction : " + ", ".join(open_numbers)
            + ". Les clôturer avant d'effacer."
        )
    result = ErasureResult()
    for claim in claims:
        if claim.anonymized_at is None:
            result.files += anonymize_claim(session, claim, storage, now)
            result.claims += 1
            if claim.claim_number:
                result.claim_numbers.append(claim.claim_number)
    for sms in session.scalars(select(SmsMessage).where(SmsMessage.phone == phone)):
        sms.phone = ERASED_PHONE
        sms.text = ERASED
        result.sms += 1
    append_event(
        session,
        actor=actor,
        action="privacy.erased",
        entity_type="subject",
        payload={
            "phone": mask_phone(phone),
            "claims": result.claims,
            "sms": result.sms,
            "files": result.files,
            "reason": reason.strip()[:300],
        },
    )
    session.flush()
    return result


def purge_expired(
    session: Session,
    *,
    storage: Storage,
    now: datetime,
    retention_days: int,
    draft_retention_days: int,
    actor: str = "system",
) -> ErasureResult:
    """À planifier chaque nuit. Ne touche que les dossiers dont l'échéance est passée."""
    submitted_limit = now - timedelta(days=retention_days)
    draft_limit = now - timedelta(days=draft_retention_days)
    expired = session.scalars(
        select(Claim).where(
            Claim.anonymized_at.is_(None),
            or_(
                (Claim.submitted_at.is_not(None)) & (Claim.created_at < submitted_limit),
                (Claim.submitted_at.is_(None)) & (Claim.created_at < draft_limit),
            ),
        )
    ).all()
    result = ErasureResult()
    for claim in expired:
        result.files += anonymize_claim(session, claim, storage, now)
        result.claims += 1
    for sms in session.scalars(
        select(SmsMessage).where(
            SmsMessage.created_at < submitted_limit, SmsMessage.phone != ERASED_PHONE
        )
    ):
        sms.phone = ERASED_PHONE
        sms.text = ERASED
        result.sms += 1
    if result.claims or result.sms:
        append_event(
            session,
            actor=actor,
            action="privacy.purged",
            entity_type="retention",
            payload={
                "claims": result.claims,
                "sms": result.sms,
                "files": result.files,
                "retention_days": retention_days,
                "draft_retention_days": draft_retention_days,
            },
        )
    session.flush()
    return result
