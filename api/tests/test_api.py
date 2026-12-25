import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimpilot.main import HostingPolicyError, create_app
from claimpilot.models import AuditEvent
from claimpilot.settings import Settings


def test_health(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["market"] == "cima_ci"


def test_markets_list(client: TestClient) -> None:
    codes = {m["code"]: m["enabled"] for m in client.get("/markets").json()}
    assert codes["cima_ci"] is True
    assert codes["eu_fr"] is False


def test_current_market(client: TestClient) -> None:
    body = client.get("/market").json()
    assert body["currency"] == "XOF"
    assert body["data_protection"]["authority"] == "ARTCI"


def test_lookup_by_phone_is_audited_with_masked_phone(client: TestClient) -> None:
    r = client.get("/policies/lookup", params={"phone": "+225 07 00 00 00 01"})
    assert r.status_code == 200
    assert r.json()[0]["policy_number"] == "CI-AUTO-0001"

    with client.app.state.session_factory() as s:  # type: ignore[attr-defined]
        evt = s.scalars(select(AuditEvent)).one()
    assert evt.action == "policy.lookup"
    assert "0700000001" not in str(evt.payload)
    assert evt.payload["query"].endswith("01")
    assert client.get("/audit/verify").json() == {
        "valid": True,
        "count": 1,
        "first_broken_seq": None,
    }


def test_lookup_not_found_still_audited(client: TestClient) -> None:
    r = client.get("/policies/lookup", params={"number": "CI-AUTO-9999"})
    assert r.status_code == 404
    assert client.get("/audit/verify").json()["count"] == 1


@pytest.mark.parametrize("params", [{}, {"number": "CI-AUTO-0001", "plate": "1234AB01"}])
def test_lookup_requires_exactly_one_criterion(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/policies/lookup", params=params).status_code == 422


def test_claims_empty(client: TestClient) -> None:
    assert client.get("/claims").json() == []


def test_strict_hosting_refuses_wrong_region(settings: Settings) -> None:
    bad = settings.model_copy(update={"hosting_region": "eu-west-3", "strict_hosting": True})
    with pytest.raises(HostingPolicyError):
        create_app(bad)


def test_allowed_region_starts(settings: Settings) -> None:
    ok = settings.model_copy(update={"hosting_region": "ci-abidjan", "strict_hosting": True})
    with TestClient(create_app(ok)) as c:
        assert c.get("/health").status_code == 200
