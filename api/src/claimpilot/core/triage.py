"""Triage d'un sinistre déclaré : couverture + contrôles + analyse des pièces → décision.

Catégories (dans cet ordre de priorité) :
  - priority         : blessés (sécurité des personnes, règle du marché)
  - potential_fraud  : score de signaux ≥ seuil du marché
  - complex          : couverture incertaine, responsabilité à établir, montant élevé,
                       véhicule immobilisé, pièce manquante, analyse peu fiable…
  - simple           : tout est réuni pour un règlement rapide

La décision est une proposition : elle entre dans la file des gestionnaires, qui la
valident ou la corrigent (voir `review`). Chaque décision est conservée et auditée.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy.orm import Session

from claimpilot.audit import append_event
from claimpilot.connectors.policy_source import PolicyRecord, PolicySource
from claimpilot.core.checks import Readings, Signal, fraud_score, run_checks
from claimpilot.core.coverage import CoverageResult, CoverageStatus, evaluate
from claimpilot.core.vision import (
    CertificateReading,
    DamageAssessment,
    PoliceReportReading,
    Vision,
)
from claimpilot.markets.base import MarketConfig
from claimpilot.models import (
    Attachment,
    AttachmentKind,
    Claim,
    ClaimStatus,
    DecidedBy,
    Severity,
    TriageCategory,
    TriageDecision,
)
from claimpilot.storage import Storage

logger = logging.getLogger("claimpilot.triage")

# En dessous, un signal isolé n'est pas mentionné comme motif de complexité.
SIGNAL_REVIEW_SCORE = 0.3


@dataclass(frozen=True)
class TriageOutcome:
    category: TriageCategory
    severity: Severity
    reasons: list[str]
    coverage: CoverageResult
    signals: list[Signal]
    fraud_score: float
    estimated_amount_minor: int | None
    injuries: bool


class TriageService:
    def __init__(
        self,
        session: Session,
        *,
        market: MarketConfig,
        policy_source: PolicySource,
        vision: Vision,
        storage: Storage,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._s = session
        self._market = market
        self._policies = policy_source
        self._vision = vision
        self._storage = storage
        self._now = now
        self._tz = ZoneInfo(market.timezone)

    def run(self, claim: Claim) -> TriageDecision | None:
        if claim.status in (ClaimStatus.CLOSED, ClaimStatus.DRAFT, ClaimStatus.COLLECTING):
            return None
        policy = self._policies.find_by_number(claim.policy_number) if claim.policy_number else None
        loss_date = self._loss_date(claim)
        readings = self._read_attachments(claim)
        outcome = self.assess(claim, policy, loss_date, readings)

        claim.estimated_amount_minor = outcome.estimated_amount_minor
        if outcome.category in (TriageCategory.PRIORITY, TriageCategory.POTENTIAL_FRAUD):
            claim.status = ClaimStatus.ESCALATED
        elif claim.status in (ClaimStatus.SUBMITTED, ClaimStatus.TRIAGED):
            claim.status = ClaimStatus.TRIAGED
        # Une nouvelle décision automatique remet le dossier en attente de validation.
        claim.reviewed_by = None
        claim.reviewed_at = None

        used_model = readings.damage is not None or readings.certificate is not None or (
            readings.report is not None
        )
        decision = TriageDecision(
            category=outcome.category,
            severity=outcome.severity,
            fraud_score=outcome.fraud_score,
            reasons=outcome.reasons,
            decided_by=DecidedBy.AI if used_model else DecidedBy.RULES,
            model_version=self._vision.model_version if used_model else None,
            coverage=outcome.coverage.to_dict(),
            signals=[s.to_dict() for s in outcome.signals],
            estimated_amount_minor=outcome.estimated_amount_minor,
            payable_minor=outcome.coverage.payable_minor,
        )
        claim.triage_decisions.append(decision)
        append_event(
            self._s,
            actor="rules" if not used_model else "ai",
            action="claim.triaged",
            entity_type="claim",
            entity_id=claim.id,
            payload={
                "category": outcome.category.value,
                "severity": outcome.severity.value,
                "coverage": outcome.coverage.status.value,
                "fraud_score": outcome.fraud_score,
                "signals": [s.code for s in outcome.signals],
            },
        )
        self._s.flush()
        return decision

    # --- décision (pure, testable sans base ni modèle) -----------------------------------

    def assess(
        self,
        claim: Claim,
        policy: PolicyRecord | None,
        loss_date: date | None,
        readings: Readings,
    ) -> TriageOutcome:
        esc = self._market.escalation
        damage = readings.damage
        injuries = bool(claim.has_injuries) or bool(
            readings.report and readings.report.injuries_mentioned
        )
        estimate = damage.estimated_cost_minor if damage and damage.shows_vehicle_damage else None
        coverage = evaluate(
            self._market,
            policy,
            loss_type=claim.loss_type,
            loss_date=loss_date,
            third_party_involved=claim.third_party_involved,
            has_injuries=injuries,
            police_report_available=claim.police_report_available,
            estimated_amount_minor=estimate,
        )
        signals = run_checks(self._s, claim, policy, loss_date, readings, self._now())
        score = fraud_score(signals)

        complex_reasons: list[str] = []
        if coverage.status != CoverageStatus.COVERED:
            complex_reasons.append(f"Couverture : {coverage.status.value}")
        if claim.third_party_involved and not claim.police_report_available:
            complex_reasons.append("Tiers impliqué sans constat ni PV : responsabilité à établir")
        if coverage.missing_documents:
            complex_reasons.append("Pièces à obtenir : " + ", ".join(coverage.missing_documents))
        if claim.vehicle_drivable is False:
            complex_reasons.append("Véhicule immobilisé : dépannage et expertise")
        if damage is None:
            complex_reasons.append("Dégâts non évalués automatiquement (pas de photo analysée)")
        elif damage.confidence < esc.min_ai_confidence:
            complex_reasons.append(f"Analyse des photos peu fiable ({damage.confidence:.0%})")
        if estimate is not None and estimate >= esc.amount_threshold_minor:
            complex_reasons.append(
                f"Montant estimé ≥ seuil ({esc.amount_threshold_minor} {self._market.currency})"
            )
        if damage and damage.severity in ("severe", "total_loss"):
            complex_reasons.append(f"Dégâts {damage.severity}")
        if "handoff_requested" in claim.flags:
            complex_reasons.append("L'assuré a demandé un conseiller")
        if SIGNAL_REVIEW_SCORE <= score < esc.fraud_score_threshold:
            complex_reasons.append(f"Signaux à vérifier (score {score:.2f})")

        reasons: list[str]
        if injuries and esc.always_on_injury:
            category = TriageCategory.PRIORITY
            reasons = ["Blessé(s) déclaré(s) ou mentionné(s) : prise en charge prioritaire"]
            reasons += complex_reasons
        elif score >= esc.fraud_score_threshold:
            category = TriageCategory.POTENTIAL_FRAUD
            reasons = [f"Score de signaux {score:.2f} ≥ seuil {esc.fraud_score_threshold}"]
            reasons += [s.detail for s in signals]
        elif complex_reasons:
            category = TriageCategory.COMPLEX
            reasons = complex_reasons
        else:
            category = TriageCategory.SIMPLE
            reasons = ["Couvert, montant sous le seuil, pièces complètes, aucun signal"]

        return TriageOutcome(
            category=category,
            severity=self._severity(claim, injuries, estimate, damage),
            reasons=reasons,
            coverage=coverage,
            signals=signals,
            fraud_score=score,
            estimated_amount_minor=estimate,
            injuries=injuries,
        )

    def _severity(
        self,
        claim: Claim,
        injuries: bool,
        estimate: int | None,
        damage: DamageAssessment | None,
    ) -> Severity:
        threshold = self._market.escalation.amount_threshold_minor
        if (
            injuries
            or claim.vehicle_drivable is False
            or (estimate is not None and estimate >= threshold)
            or (damage is not None and damage.severity in ("severe", "total_loss"))
        ):
            return Severity.HIGH
        if (
            claim.third_party_involved
            or (estimate is not None and estimate >= threshold // 5)
            or (damage is not None and damage.severity == "moderate")
        ):
            return Severity.MEDIUM
        return Severity.LOW

    # --- lecture des pièces --------------------------------------------------------------

    def _loss_date(self, claim: Claim) -> date | None:
        if claim.occurred_at is None:
            return None
        at = claim.occurred_at
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        return at.astimezone(self._tz).date()

    def _read_attachments(self, claim: Claim) -> Readings:
        photos: list[tuple[bytes, str]] = []
        certificate: CertificateReading | None = None
        report: PoliceReportReading | None = None
        for att in claim.attachments:
            if att.kind == AttachmentKind.PHOTO:
                data = self._load(att)
                if data is not None:
                    photos.append((data, att.mime_type))
            elif att.kind == AttachmentKind.INSURANCE_CERTIFICATE and certificate is None:
                certificate = self._cached(att, "certificate", CertificateReading)
            elif att.kind in (AttachmentKind.POLICE_REPORT, AttachmentKind.ACCIDENT_REPORT):
                report = report or self._cached(att, "report", PoliceReportReading)
        damage = None
        if photos:
            hint = (
                f"{self._market.name}, prix en {self._market.currency} "
                f"({self._market.currency_minor_units} décimale(s))"
            )
            damage = self._vision.assess_damage(photos, claim.description, hint)
        return Readings(damage=damage, certificate=certificate, report=report)

    def _cached[T: BaseModel](
        self, att: Attachment, key: str, model: type[T]
    ) -> T | None:
        """Lit un document une seule fois : le relevé est gardé dans les métadonnées."""
        meta: dict[str, Any] = dict(att.metadata_json or {})
        if key in meta:
            try:
                return model.model_validate(meta[key])
            except ValueError:
                pass
        data = self._load(att)
        if data is None:
            return None
        reading: Any
        if key == "certificate":
            reading = self._vision.read_certificate(data, att.mime_type)
        else:
            reading = self._vision.read_police_report(data, att.mime_type)
        if reading is not None:
            meta[key] = reading.model_dump(mode="json")
            att.metadata_json = meta
        return reading if isinstance(reading, model) else None

    def _load(self, att: Attachment) -> bytes | None:
        try:
            return self._storage.get(att.storage_key)
        except (OSError, ValueError):
            logger.warning("Pièce %s illisible dans le stockage", att.id)
            return None
