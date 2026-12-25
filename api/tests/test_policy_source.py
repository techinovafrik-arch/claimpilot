from datetime import date

import pytest

from claimpilot.connectors.policy_source import MockPolicySource
from claimpilot.markets.base import load_market


@pytest.fixture
def source() -> MockPolicySource:
    return MockPolicySource.from_market(load_market("cima_ci"))


def test_find_by_number_case_insensitive(source: MockPolicySource) -> None:
    found = source.find_by_number(" ci-auto-0001 ")
    assert found is not None and found.holder_name == "Client Démo Un"
    assert source.find_by_number("CI-AUTO-9999") is None


def test_find_by_phone_any_format(source: MockPolicySource) -> None:
    assert [p.policy_number for p in source.find_by_phone("07 00 00 00 01")] == ["CI-AUTO-0001"]
    assert source.find_by_phone("pas un numero") == []


def test_find_by_plate_normalized(source: MockPolicySource) -> None:
    assert [p.policy_number for p in source.find_by_plate("5678 cd 01")] == ["CI-AUTO-0002"]


def test_in_force(source: MockPolicySource) -> None:
    active = source.find_by_number("CI-AUTO-0001")
    expired = source.find_by_number("CI-AUTO-0002")
    assert active is not None and expired is not None
    assert active.in_force_on(date(2026, 12, 25))
    assert not active.in_force_on(date(2027, 1, 1))
    assert not expired.in_force_on(date(2026, 3, 1))  # statut "expired"
    assert "DOMMAGES" in active.guarantee_codes()


def test_market_without_fixtures_is_empty() -> None:
    eu = MockPolicySource.from_market(load_market("eu_fr"))
    assert eu.find_by_number("X") is None
