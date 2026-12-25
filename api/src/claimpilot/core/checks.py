"""Contrôles de cohérence et signaux de fraude.

Chaque contrôle produit un signal expliqué et pondéré. Le score combine les signaux
(1 - Π(1 - poids)) : plusieurs signaux faibles comptent, un seul ne suffit jamais à
conclure. Un signal ne refuse rien : il oriente le dossier vers un gestionnaire.

Les poids sont des valeurs de départ, à recalibrer sur le banc d'évaluation puis sur
les sinistres réels du pilote.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claimpilot.connectors.policy_source import PolicyRecord
from claimpilot.core.vision import CertificateReading, DamageAssessment, PoliceReportReading
from claimpilot.markets.base import normalize_plate
from claimpilot.models import Attachment, Claim, ClaimStatus

RECENT_POLICY_DAYS = 30
NEAR_END_DAYS = 7
FREQUENCY_WINDOW_DAYS = 365


@dataclass(frozen=True)
class Signal:
    code: str
    weight: float
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Readings:
    """Ce que la vision a pu lire dans les pièces (None = pas lu ou pas de pièce)."""

    damage: DamageAssessment | None = None
    certificate: CertificateReading | None = None
    report: PoliceReportReading | None = None


def fraud_score(signals: list[Signal]) -> float:
    remaining = 1.0
    for s in signals:
        remaining *= 1.0 - s.weight
    return round(1.0 - remaining, 3)


def run_checks(
    session: Session,
    claim: Claim,
    policy: PolicyRecord | None,
    loss_date: date | None,
    readings: Readings,
    now: datetime,
) -> list[Signal]:
    signals: list[Signal] = []
    signals += _policy_timing(policy, loss_date)
    if "possibly_late_declaration" in claim.flags:
        signals.append(
            Signal("late_declaration", 0.15, "Déclaré après le délai contractuel.")
        )
    signals += _duplicates(session, claim)
    signals += _frequency(session, claim, now)
    signals += _certificate(claim, policy, loss_date, readings.certificate)
    signals += _report(claim, loss_date, readings.report)
    signals += _damage(readings.damage)
    return signals


def _policy_timing(policy: PolicyRecord | None, loss_date: date | None) -> list[Signal]:
    if policy is None or loss_date is None:
        return []
    out: list[Signal] = []
    since_start = (loss_date - policy.start_date).days
    if 0 <= since_start < RECENT_POLICY_DAYS:
        out.append(
            Signal(
                "policy_recent_start",
                0.35,
                f"Sinistre {since_start} jour(s) après la souscription.",
            )
        )
    until_end = (policy.end_date - loss_date).days
    if 0 <= until_end < NEAR_END_DAYS:
        out.append(
            Signal("policy_near_end", 0.1, f"Sinistre {until_end} jour(s) avant l'échéance.")
        )
    return out


def _duplicates(session: Session, claim: Claim) -> list[Signal]:
    hashes = {a.sha256 for a in claim.attachments}
    if not hashes:
        return []
    reused = session.scalars(
        select(Attachment.sha256)
        .where(Attachment.sha256.in_(hashes), Attachment.claim_id != claim.id)
        .distinct()
    ).all()
    if not reused:
        return []
    return [
        Signal(
            "duplicate_attachment",
            0.6,
            f"{len(reused)} pièce(s) déjà envoyée(s) dans un autre dossier.",
        )
    ]


def _frequency(session: Session, claim: Claim, now: datetime) -> list[Signal]:
    if not claim.policy_number:
        return []
    since = now - timedelta(days=FREQUENCY_WINDOW_DAYS)
    count = session.scalar(
        select(func.count())
        .select_from(Claim)
        .where(
            Claim.policy_number == claim.policy_number,
            Claim.id != claim.id,
            Claim.submitted_at.is_not(None),
            Claim.submitted_at >= since,
            Claim.status != ClaimStatus.DRAFT,
        )
    ) or 0
    if count >= 2:
        return [Signal("frequent_claims", 0.3, f"{count} autres sinistres sur 12 mois.")]
    if count == 1:
        return [Signal("frequent_claims", 0.1, "1 autre sinistre sur 12 mois.")]
    return []


def _certificate(
    claim: Claim,
    policy: PolicyRecord | None,
    loss_date: date | None,
    cert: CertificateReading | None,
) -> list[Signal]:
    if cert is None or not cert.is_certificate:
        return []
    out: list[Signal] = []
    expected_number = claim.policy_number
    if cert.policy_number and expected_number and _norm(cert.policy_number) != _norm(
        expected_number
    ):
        out.append(
            Signal(
                "certificate_policy_mismatch",
                0.6,
                f"Attestation au n° {cert.policy_number}, contrat déclaré {expected_number}.",
            )
        )
    plate = policy.vehicle_plate if policy else None
    if cert.vehicle_plate and plate and normalize_plate(cert.vehicle_plate) != normalize_plate(
        plate
    ):
        out.append(
            Signal(
                "certificate_plate_mismatch",
                0.5,
                f"Attestation pour {cert.vehicle_plate}, contrat pour {plate}.",
            )
        )
    if cert.valid_to and loss_date and cert.valid_to < loss_date:
        out.append(
            Signal(
                "certificate_expired",
                0.3,
                f"Attestation expirée le {cert.valid_to:%d/%m/%Y}, avant le sinistre.",
            )
        )
    return out


def _report(
    claim: Claim, loss_date: date | None, report: PoliceReportReading | None
) -> list[Signal]:
    if report is None or not report.is_report:
        return []
    out: list[Signal] = []
    if report.accident_date and loss_date and abs((report.accident_date - loss_date).days) > 1:
        out.append(
            Signal(
                "report_date_mismatch",
                0.4,
                f"PV / constat daté du {report.accident_date:%d/%m/%Y}, "
                f"déclaré le {loss_date:%d/%m/%Y}.",
            )
        )
    third = next((p.vehicle_plate for p in claim.parties if p.vehicle_plate), None)
    plates = {normalize_plate(p) for p in report.plates}
    if third and plates and normalize_plate(third) not in plates:
        out.append(
            Signal(
                "report_plate_mismatch",
                0.25,
                f"La plaque du tiers ({third}) n'apparaît pas sur le document.",
            )
        )
    if report.injuries_mentioned and claim.has_injuries is False:
        out.append(
            Signal(
                "undeclared_injuries",
                0.3,
                "Le document mentionne des blessés, l'assuré a déclaré qu'il n'y en avait pas.",
            )
        )
    return out


def _damage(damage: DamageAssessment | None) -> list[Signal]:
    if damage is None:
        return []
    out: list[Signal] = []
    if not damage.shows_vehicle_damage:
        out.append(
            Signal("no_visible_damage", 0.2, "Les photos ne montrent pas de dégâts visibles.")
        )
    if damage.consistent_with_description is False:
        out.append(
            Signal(
                "damage_inconsistent",
                0.35,
                damage.inconsistency_note or "Dégâts visibles incohérents avec le récit.",
            )
        )
    if damage.photo_concerns:
        out.append(Signal("photo_concerns", 0.3, "; ".join(damage.photo_concerns)[:300]))
    return out


def _norm(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())
