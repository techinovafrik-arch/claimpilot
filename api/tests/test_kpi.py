"""Indicateurs du tableau de bord."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from test_triage import declare_via_api


def test_kpis_after_declaration_review_and_abandon(client: TestClient) -> None:
    empty = client.get("/kpi").json()
    assert empty["started"] == 0 and empty["completion_rate"] is None

    claim_id = declare_via_api(client)
    r = client.post(
        f"/claims/{claim_id}/review",
        json={"action": "reclassify", "category": "simple", "note": "photos reçues par mail"},
    )
    assert r.status_code == 200, r.text
    client.post("/dev/sms", json={"from": "0700000004", "text": "Bonjour"})  # puis abandon

    client.app.state.now = lambda: datetime.now(UTC) + timedelta(hours=25)  # type: ignore[attr-defined]
    k = client.get("/kpi", params={"days": 7}).json()
    assert k["started"] == 2 and k["submitted"] == 1 and k["completion_rate"] == 0.5
    assert k["abandoned"] == 1
    assert k["by_channel"] == {"web": 1}
    assert k["by_category"] == {"simple": 1}  # dernière décision : celle du gestionnaire
    assert k["reviewed"] == 1 and k["review_rate"] == 1.0
    assert k["disagreement_rate"] == 1.0  # complexe proposé, reclassé simple
    assert k["sms_by_purpose"]["ack"] == 1 and k["sms_failed"] == 0
    assert sum(d["submitted"] for d in k["daily"]) == 1 and len(k["daily"]) == 8
    assert k["median_minutes_to_declare"] is not None

    assert client.get("/kpi", params={"days": 0}).status_code == 422
