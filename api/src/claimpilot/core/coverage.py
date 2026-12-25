"""Moteur de couverture déterministe.

Répond à : le contrat couvre-t-il ce sinistre, par quelle garantie, avec quelle franchise,
et quelles pièces manquent ? Aucune IA ici : seulement le contrat, le pack marché et les
faits déclarés. Le résultat est une proposition, validée par un gestionnaire.

⚠️ Règles de travail alignées sur un contrat auto CIMA type ; à confronter aux conditions
générales de l'assureur pilote.
"""

import enum
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from claimpilot.connectors.policy_source import PolicyRecord
from claimpilot.markets.base import MarketConfig
from claimpilot.models import LossType


class CoverageStatus(enum.StrEnum):
    COVERED = "covered"  # une garantie indemnise les dégâts du véhicule assuré
    PARTIAL = "partial"  # seuls la RC / le recours s'appliquent (dommages propres non garantis)
    NOT_COVERED = "not_covered"
    TO_REVIEW = "to_review"  # information manquante : décision du gestionnaire


@dataclass(frozen=True)
class Reason:
    code: str
    label: str


@dataclass(frozen=True)
class GuaranteeLine:
    code: str
    label: str
    deductible_minor: int
    sum_insured_minor: int | None


@dataclass(frozen=True)
class CoverageResult:
    status: CoverageStatus
    own_damage: list[GuaranteeLine] = field(default_factory=list)
    liability: list[str] = field(default_factory=list)  # RC, DR, IC mobilisables
    missing_documents: list[str] = field(default_factory=list)
    reasons: list[Reason] = field(default_factory=list)
    payable_minor: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    @property
    def reason_codes(self) -> list[str]:
        return [r.code for r in self.reasons]


def evaluate(
    market: MarketConfig,
    policy: PolicyRecord | None,
    *,
    loss_type: LossType | None,
    loss_date: date | None,
    third_party_involved: bool | None,
    has_injuries: bool | None,
    police_report_available: bool | None,
    estimated_amount_minor: int | None,
) -> CoverageResult:
    reasons: list[Reason] = []
    missing: list[str] = []

    if policy is None:
        return CoverageResult(
            CoverageStatus.TO_REVIEW,
            reasons=[Reason("policy_unknown", "Contrat non identifié : à rechercher.")],
        )
    if loss_date is None:
        reasons.append(Reason("loss_date_unknown", "Date du sinistre inconnue."))
    elif not policy.in_force_on(loss_date):
        return CoverageResult(
            CoverageStatus.NOT_COVERED,
            reasons=[
                Reason(
                    "policy_not_in_force",
                    f"Contrat non en vigueur le {loss_date:%d/%m/%Y} "
                    f"(du {policy.start_date:%d/%m/%Y} au {policy.end_date:%d/%m/%Y}, "
                    f"statut {policy.status.value}).",
                )
            ],
        )

    held = {c.guarantee_code: c for c in policy.coverages}
    liability: list[str] = []

    # Dommages aux tiers et victimes : RC obligatoire ; conducteur : individuelle conducteur.
    if third_party_involved or has_injuries:
        if "RC" in held:
            liability.append("RC")
            reasons.append(
                Reason("rc_applies", "RC : prend en charge les dommages causés aux tiers.")
            )
        else:
            reasons.append(Reason("rc_missing", "RC obligatoire absente du contrat."))
    if has_injuries:
        missing.append("police_report")
        if "IC" in held:
            liability.append("IC")
            reasons.append(Reason("ic_applies", "Individuelle conducteur souscrite."))
    if third_party_involved and "DR" in held:
        liability.append("DR")
        reasons.append(
            Reason("dr_applies", "Défense et recours : recours possible contre le tiers.")
        )
    if third_party_involved and not police_report_available and "police_report" not in missing:
        missing.append("accident_report")

    if loss_type is None:
        reasons.append(Reason("loss_type_unknown", "Type de sinistre non précisé."))
        return CoverageResult(
            CoverageStatus.TO_REVIEW,
            liability=liability,
            missing_documents=missing,
            reasons=reasons,
        )
    if loss_type == LossType.THEFT and not police_report_available:
        missing.append("theft_complaint")
        reasons.append(Reason("theft_complaint", "Vol : récépissé de plainte obligatoire."))

    lines: list[GuaranteeLine] = []
    for code in market.loss_type_guarantees.get(loss_type, []):
        cov = held.get(code)
        if cov is None:
            continue
        spec = market.guarantee(code)
        deductible = cov.deductible_minor or (spec.default_deductible_minor if spec else 0)
        lines.append(
            GuaranteeLine(code, spec.label if spec else code, deductible, cov.sum_insured_minor)
        )

    if lines:
        status = CoverageStatus.TO_REVIEW if loss_date is None else CoverageStatus.COVERED
        main = lines[0]
        reasons.append(
            Reason(
                "own_damage_covered",
                f"Dégâts du véhicule couverts par « {main.label} » "
                f"(franchise {main.deductible_minor} {market.currency}).",
            )
        )
        payable = _payable(main, estimated_amount_minor)
        return CoverageResult(status, lines, liability, missing, reasons, payable)

    if third_party_involved and loss_type == LossType.COLLISION:
        reasons.append(
            Reason(
                "own_damage_not_covered_recourse",
                "Dégâts du véhicule non garantis par le contrat ; indemnisation possible par "
                "l'assureur du tiers s'il est responsable.",
            )
        )
        return CoverageResult(CoverageStatus.PARTIAL, [], liability, missing, reasons)

    reasons.append(
        Reason(
            "no_guarantee_for_loss_type",
            f"Aucune garantie du contrat ne couvre ce type de sinistre ({loss_type.value}).",
        )
    )
    status = CoverageStatus.PARTIAL if liability else CoverageStatus.NOT_COVERED
    return CoverageResult(status, [], liability, missing, reasons)


def _payable(line: GuaranteeLine, estimate: int | None) -> int | None:
    if estimate is None:
        return None
    capped = estimate if line.sum_insured_minor is None else min(estimate, line.sum_insured_minor)
    return max(0, capped - line.deductible_minor)
