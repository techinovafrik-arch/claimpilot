"""Validation humaine d'un triage (file des gestionnaires).

Le gestionnaire valide la proposition, la reclasse, ou clôture le dossier. Chaque action
crée une décision « human » (l'historique des décisions automatiques reste visible) et un
événement d'audit. Reclasser ou clôturer exige un commentaire.
"""

import enum
from datetime import datetime

from sqlalchemy.orm import Session

from claimpilot.audit import append_event
from claimpilot.models import (
    Claim,
    ClaimStatus,
    DecidedBy,
    Severity,
    TriageCategory,
    TriageDecision,
)


class ReviewAction(enum.StrEnum):
    APPROVE = "approve"
    RECLASSIFY = "reclassify"
    CLOSE = "close"


class ReviewError(ValueError):
    pass


def latest_decision(claim: Claim) -> TriageDecision | None:
    return max(claim.triage_decisions, key=lambda d: d.id or 0, default=None)


def review(
    session: Session,
    claim: Claim,
    *,
    handler: str,
    action: ReviewAction,
    now: datetime,
    category: TriageCategory | None = None,
    note: str | None = None,
    actor: str | None = None,  # "user:<id>" pour un gestionnaire connecté
) -> TriageDecision:
    handler = handler.strip()
    note = (note or "").strip() or None
    if not handler:
        raise ReviewError("Nom du gestionnaire obligatoire.")
    if claim.status == ClaimStatus.CLOSED:
        raise ReviewError("Dossier déjà clôturé.")
    previous = latest_decision(claim)
    if previous is None and action == ReviewAction.APPROVE:
        raise ReviewError("Aucune proposition de triage à valider.")
    if action in (ReviewAction.RECLASSIFY, ReviewAction.CLOSE) and note is None:
        raise ReviewError("Un commentaire est obligatoire pour reclasser ou clôturer.")
    if action == ReviewAction.RECLASSIFY and category is None:
        raise ReviewError("Indiquer la nouvelle catégorie.")

    if action == ReviewAction.APPROVE:
        assert previous is not None
        final_category = previous.category
    elif action == ReviewAction.RECLASSIFY:
        assert category is not None
        final_category = category
    else:
        final_category = previous.category if previous else TriageCategory.COMPLEX

    decision = TriageDecision(
        category=final_category,
        severity=previous.severity if previous else Severity.MEDIUM,
        fraud_score=previous.fraud_score if previous else 0.0,
        reasons=[f"{action.value} par {handler}"],
        decided_by=DecidedBy.HUMAN,
        coverage=dict(previous.coverage) if previous else {},
        signals=list(previous.signals) if previous else [],
        estimated_amount_minor=previous.estimated_amount_minor if previous else None,
        payable_minor=previous.payable_minor if previous else None,
        note=note,
    )
    claim.triage_decisions.append(decision)
    if action == ReviewAction.CLOSE:
        claim.status = ClaimStatus.CLOSED
    elif final_category in (TriageCategory.PRIORITY, TriageCategory.POTENTIAL_FRAUD):
        claim.status = ClaimStatus.ESCALATED
    else:
        claim.status = ClaimStatus.TRIAGED
    claim.reviewed_by = handler[:100]
    claim.reviewed_at = now
    append_event(
        session,
        actor=actor or f"handler:{handler[:80]}",
        action="claim.reviewed",
        entity_type="claim",
        entity_id=claim.id,
        payload={
            "action": action.value,
            "from": previous.category.value if previous else None,
            "to": final_category.value,
            "status": claim.status.value,
        },
    )
    session.flush()
    return decision
