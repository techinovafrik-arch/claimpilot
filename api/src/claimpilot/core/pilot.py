"""Interrupteur du pilote : voie rapide pour les sinistres simples, coupable à tout moment.

Éteint par défaut. Allumé, un dossier classé « simple » ET couvert reçoit tout de suite
les étapes suivantes (pièces, devis, réparation) ; aucune indemnité n'est annoncée et un
gestionnaire valide toujours le paiement. Éteint, tout repasse par le circuit humain
classique. Chaque bascule est journalisée avec son auteur.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from claimpilot.audit import append_event
from claimpilot.models import AppSetting

FAST_TRACK_KEY = "fast_track_enabled"


@dataclass(frozen=True)
class PilotState:
    fast_track_enabled: bool
    updated_by: str | None
    updated_at: datetime | None


def pilot_state(session: Session) -> PilotState:
    row = session.get(AppSetting, FAST_TRACK_KEY)
    if row is None:
        return PilotState(False, None, None)
    return PilotState(row.value is True, row.updated_by, row.updated_at)


def fast_track_enabled(session: Session) -> bool:
    return pilot_state(session).fast_track_enabled


def set_fast_track(
    session: Session, enabled: bool, *, actor: str, now: datetime, reason: str | None = None
) -> PilotState:
    row = session.get(AppSetting, FAST_TRACK_KEY)
    previous = row.value is True if row else False
    if row is None:
        row = AppSetting(key=FAST_TRACK_KEY, value=enabled, updated_by=actor, updated_at=now)
        session.add(row)
    else:
        row.value = enabled
        row.updated_by = actor
        row.updated_at = now
    if previous != enabled:
        append_event(
            session,
            actor=actor,
            action="pilot.fast_track_enabled" if enabled else "pilot.fast_track_disabled",
            entity_type="setting",
            entity_id=FAST_TRACK_KEY,
            payload={"reason": (reason or "").strip()[:300] or None},
        )
    session.flush()
    return PilotState(enabled, actor, now)
