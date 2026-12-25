"""Moteur de couverture CIMA : règles déterministes sur les contrats de démonstration."""

from datetime import date

import pytest

from claimpilot.connectors.policy_source import MockPolicySource, PolicyRecord
from claimpilot.core.coverage import CoverageResult, CoverageStatus, evaluate
from claimpilot.markets.base import load_market
from claimpilot.models import LossType

MARKET = load_market("cima_ci")
SOURCE = MockPolicySource.from_market(MARKET)
DAY = date(2026, 12, 20)


def policy(number: str) -> PolicyRecord:
    found = SOURCE.find_by_number(number)
    assert found is not None
    return found


def run(number: str | None, **kw: object) -> CoverageResult:
    args: dict[str, object] = {
        "loss_type": LossType.COLLISION,
        "loss_date": DAY,
        "third_party_involved": False,
        "has_injuries": False,
        "police_report_available": False,
        "estimated_amount_minor": None,
    }
    args.update(kw)
    return evaluate(MARKET, policy(number) if number else None, **args)  # type: ignore[arg-type]


def test_every_loss_type_is_mapped_in_both_packs() -> None:
    for code in ("cima_ci", "eu_fr"):
        market = load_market(code)
        assert set(market.loss_type_guarantees) == set(LossType)


def test_unknown_policy_goes_to_review() -> None:
    result = run(None)
    assert result.status == CoverageStatus.TO_REVIEW
    assert result.reason_codes == ["policy_unknown"]


def test_expired_policy_is_not_covered() -> None:
    result = run("CI-AUTO-0002")
    assert result.status == CoverageStatus.NOT_COVERED
    assert "policy_not_in_force" in result.reason_codes


def test_policy_not_yet_started_is_not_covered() -> None:
    result = run("CI-AUTO-0005", loss_date=date(2026, 12, 1))
    assert result.status == CoverageStatus.NOT_COVERED


def test_own_damage_payable_after_deductible_and_cap() -> None:
    covered = run("CI-AUTO-0001", estimated_amount_minor=300_000)
    assert covered.status == CoverageStatus.COVERED
    assert covered.payable_minor == 250_000  # franchise 50 000
    capped = run("CI-AUTO-0001", estimated_amount_minor=20_000_000)
    assert capped.payable_minor == 8_000_000 - 50_000
    below = run("CI-AUTO-0001", estimated_amount_minor=30_000)
    assert below.payable_minor == 0


def test_glass_uses_its_own_guarantee() -> None:
    result = run("CI-AUTO-0001", loss_type=LossType.GLASS, estimated_amount_minor=100_000)
    assert result.own_damage[0].code == "BRIS_GLACE"
    assert result.payable_minor == 90_000


def test_third_party_only_policy_gives_recourse_not_own_damage() -> None:
    result = run("CI-AUTO-0004", third_party_involved=True, police_report_available=True)
    assert result.status == CoverageStatus.PARTIAL
    assert result.liability == ["RC", "DR"]
    assert "own_damage_not_covered_recourse" in result.reason_codes


def test_single_vehicle_on_third_party_policy_is_not_covered() -> None:
    result = run("CI-AUTO-0004")
    assert result.status == CoverageStatus.NOT_COVERED


@pytest.mark.parametrize(
    ("kw", "missing"),
    [
        ({"third_party_involved": True}, ["accident_report"]),
        ({"third_party_involved": True, "police_report_available": True}, []),
        ({"has_injuries": True, "third_party_involved": True}, ["police_report"]),
    ],
)
def test_missing_documents(kw: dict[str, bool], missing: list[str]) -> None:
    assert run("CI-AUTO-0001", **kw).missing_documents == missing


def test_theft_needs_a_complaint() -> None:
    result = run("CI-AUTO-0003", loss_type=LossType.THEFT)
    assert result.status == CoverageStatus.COVERED
    assert result.missing_documents == ["theft_complaint"]


def test_unknown_loss_type_or_date_goes_to_review() -> None:
    assert run("CI-AUTO-0001", loss_type=None).status == CoverageStatus.TO_REVIEW
    assert run("CI-AUTO-0001", loss_date=None).status == CoverageStatus.TO_REVIEW
