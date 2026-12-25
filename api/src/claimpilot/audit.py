"""Journal d'audit en ajout seul, chaîné par SHA-256.

Chaque événement contient le hash du précédent : toute modification ou suppression
d'une ligne casse la chaîne et est détectée par `verify_chain`.
Les mises à jour / suppressions via l'ORM sont bloquées. En production (Postgres),
ajouter aussi un trigger qui refuse UPDATE/DELETE sur `audit_events` et sérialiser
les écritures (verrou consultatif) pour éviter deux événements avec le même prev_hash.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.orm import Mapper, Session

from claimpilot.models import AuditEvent

GENESIS_HASH = "0" * 64


class AuditImmutableError(RuntimeError):
    pass


@event.listens_for(AuditEvent, "before_update")
def _refuse_update(_mapper: Mapper[Any], _conn: Any, _target: AuditEvent) -> None:
    raise AuditImmutableError("Les événements d'audit ne peuvent pas être modifiés.")


@event.listens_for(AuditEvent, "before_delete")
def _refuse_delete(_mapper: Mapper[Any], _conn: Any, _target: AuditEvent) -> None:
    raise AuditImmutableError("Les événements d'audit ne peuvent pas être supprimés.")


def _normalize_ts(dt: datetime) -> str:
    """Horodatage UTC sans tz, identique quelle que soit la base (SQLite perd la tz)."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt.isoformat(timespec="microseconds")


def compute_hash(
    *,
    prev_hash: str,
    occurred_at: datetime,
    actor: str,
    action: str,
    entity_type: str | None,
    entity_id: str | None,
    payload: dict[str, Any],
) -> str:
    body = json.dumps(
        {
            "prev_hash": prev_hash,
            "occurred_at": _normalize_ts(occurred_at),
            "actor": actor,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "payload": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def append_event(
    session: Session,
    *,
    actor: str,
    action: str,
    entity_type: str | None = None,
    entity_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> AuditEvent:
    """Ajoute un événement au journal (flush, sans commit)."""
    payload = json.loads(json.dumps(payload or {}, default=str))  # forme JSON stable
    last = session.scalars(select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1)).first()
    prev_hash = last.hash if last else GENESIS_HASH
    occurred_at = datetime.now(UTC)
    evt = AuditEvent(
        occurred_at=occurred_at,
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
        prev_hash=prev_hash,
        hash=compute_hash(
            prev_hash=prev_hash,
            occurred_at=occurred_at,
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload,
        ),
    )
    session.add(evt)
    session.flush()
    return evt


@dataclass(frozen=True)
class ChainVerification:
    valid: bool
    count: int
    first_broken_seq: int | None = None


def verify_chain(session: Session) -> ChainVerification:
    prev_hash = GENESIS_HASH
    count = 0
    for evt in session.scalars(select(AuditEvent).order_by(AuditEvent.seq)):
        expected = compute_hash(
            prev_hash=prev_hash,
            occurred_at=evt.occurred_at,
            actor=evt.actor,
            action=evt.action,
            entity_type=evt.entity_type,
            entity_id=evt.entity_id,
            payload=evt.payload,
        )
        if evt.prev_hash != prev_hash or evt.hash != expected:
            return ChainVerification(valid=False, count=count, first_broken_seq=evt.seq)
        prev_hash = evt.hash
        count += 1
    return ChainVerification(valid=True, count=count)


def mask_phone(phone: str) -> str:
    """Masque un numéro pour le journal (garde les 2 derniers chiffres)."""
    digits = [c for c in phone if c.isdigit()]
    if len(digits) <= 2:
        return "*" * len(digits)
    return "*" * (len(digits) - 2) + "".join(digits[-2:])
