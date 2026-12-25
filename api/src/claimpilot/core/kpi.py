"""Indicateurs du pilote : volume, parcours de déclaration, triage, revue humaine, SMS.

Calculés à la volée sur la période (volumes d'un pilote : quelques milliers de dossiers).
Au-delà, passer à des agrégats SQL ou une table de faits alimentée chaque nuit.
"""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from claimpilot.models import (
    Claim,
    ClaimStatus,
    DecidedBy,
    SmsDirection,
    SmsMessage,
    SmsStatus,
    TriageDecision,
)


class DayCount(BaseModel):
    day: date
    submitted: int


class Kpis(BaseModel):
    period_days: int
    since: datetime
    started: int  # conversations ouvertes (dossiers créés)
    submitted: int  # déclarations complètes
    completion_rate: float | None
    abandoned: int  # commencées il y a plus de 24 h, jamais terminées
    median_minutes_to_declare: float | None
    by_channel: dict[str, int]
    by_category: dict[str, int]  # dernière catégorie connue
    by_coverage: dict[str, int]
    escalated: int
    reviewed: int
    review_rate: float | None
    median_hours_to_review: float | None
    # Revues humaines qui changent la catégorie proposée (IA ou règles).
    disagreement_rate: float | None
    simple_rate: float | None  # candidats au traitement accéléré
    fast_tracked: int  # dossiers passés par la voie rapide (interrupteur du pilote)
    csat_responses: int
    csat_average: float | None  # 1 à 5
    csat_response_rate: float | None  # réponses / déclarations où la question a été posée
    csat_distribution: dict[str, int]
    estimated_total_minor: int
    payable_total_minor: int
    sms_sent: int
    sms_failed: int
    sms_by_purpose: dict[str, int]
    daily: list[DayCount]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def compute_kpis(session: Session, *, now: datetime, days: int, timezone: str) -> Kpis:
    since = now - timedelta(days=days)
    tz = ZoneInfo(timezone)
    claims = session.scalars(
        select(Claim)
        .options(selectinload(Claim.triage_decisions))
        .where(Claim.created_at >= since)
    ).all()

    submitted = [c for c in claims if c.submitted_at is not None]
    abandoned = [
        c
        for c in claims
        if c.submitted_at is None
        and c.status == ClaimStatus.COLLECTING
        and _aware(c.created_at) <= now - timedelta(hours=24)
    ]

    declare_minutes = [
        (_aware(c.submitted_at) - _aware(c.created_at)).total_seconds() / 60
        for c in submitted
        if c.submitted_at is not None
    ]

    by_category: Counter[str] = Counter()
    by_coverage: Counter[str] = Counter()
    estimated_total = payable_total = 0
    reviews = disagreements = 0
    for c in submitted:
        decisions: list[TriageDecision] = sorted(c.triage_decisions, key=lambda d: d.id)
        if not decisions:
            continue
        last = decisions[-1]
        by_category[last.category.value] += 1
        status = (last.coverage or {}).get("status")
        if status:
            by_coverage[str(status)] += 1
        estimated_total += last.estimated_amount_minor or 0
        payable_total += last.payable_minor or 0
        proposed = None
        for d in decisions:
            if d.decided_by != DecidedBy.HUMAN:
                proposed = d.category
            elif proposed is not None:
                reviews += 1
                disagreements += d.category != proposed

    reviewed = [c for c in submitted if c.reviewed_at is not None]
    review_hours = [
        (_aware(c.reviewed_at) - _aware(c.submitted_at)).total_seconds() / 3600
        for c in reviewed
        if c.reviewed_at is not None and c.submitted_at is not None
    ]

    daily_counts = Counter(
        _aware(c.submitted_at).astimezone(tz).date() for c in submitted if c.submitted_at
    )
    start_day = since.astimezone(tz).date()
    days_in_period = [start_day + timedelta(days=i) for i in range(days + 1)]
    daily = [DayCount(day=d, submitted=daily_counts.get(d, 0)) for d in days_in_period]

    scores = [c.csat_score for c in submitted if c.csat_score is not None]
    # La question n'est pas posée quand il y a des blessés.
    asked = [c for c in submitted if c.has_injuries is not True or c.csat_score is not None]

    sms = session.scalars(
        select(SmsMessage).where(
            SmsMessage.created_at >= since, SmsMessage.direction == SmsDirection.OUTBOUND
        )
    ).all()

    return Kpis(
        period_days=days,
        since=since,
        started=len(claims),
        submitted=len(submitted),
        completion_rate=_rate(len(submitted), len(claims)),
        abandoned=len(abandoned),
        median_minutes_to_declare=round(median(declare_minutes), 1) if declare_minutes else None,
        by_channel=dict(Counter(c.channel.value for c in submitted)),
        by_category=dict(by_category),
        by_coverage=dict(by_coverage),
        escalated=sum(c.status == ClaimStatus.ESCALATED for c in submitted),
        reviewed=len(reviewed),
        review_rate=_rate(len(reviewed), len(submitted)),
        median_hours_to_review=round(median(review_hours), 1) if review_hours else None,
        disagreement_rate=_rate(disagreements, reviews),
        simple_rate=_rate(by_category.get("simple", 0), len(submitted)),
        fast_tracked=sum("fast_track" in (c.flags or []) for c in submitted),
        csat_responses=len(scores),
        csat_average=round(sum(scores) / len(scores), 2) if scores else None,
        csat_response_rate=_rate(len(scores), len(asked)),
        csat_distribution={str(k): scores.count(k) for k in range(1, 6)},
        estimated_total_minor=estimated_total,
        payable_total_minor=payable_total,
        sms_sent=sum(m.status == SmsStatus.SENT for m in sms),
        sms_failed=sum(m.status == SmsStatus.FAILED for m in sms),
        sms_by_purpose=dict(Counter(m.purpose for m in sms)),
        daily=daily,
    )
