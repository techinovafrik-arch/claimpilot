"""Phase 4 : interrupteur du pilote, suivi de l'assuré, satisfaction, droits ARTCI."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_fnol import Chat, ScriptedExtractor
from test_triage import ANSWERS, Harness, declare_via_api, latest, rng

from claimpilot.audit import verify_chain
from claimpilot.core import texts
from claimpilot.eval.scenarios import fraud_certificate_mismatch, simple_single_vehicle
from claimpilot.markets.base import load_market
from claimpilot.models import AuditEvent, Conversation, LossType, MessageRole, TriageCategory

PHONE = "+2250700000001"
MARKET = load_market("cima_ci")


def _agent_text(session: Session, claim_id: str) -> str:
    conv = session.scalars(select(Conversation).where(Conversation.claim_id == claim_id)).one()
    return " ".join(m.content for m in conv.messages if m.role == MessageRole.AGENT)


# --- satisfaction --------------------------------------------------------------------------


def test_satisfaction_is_asked_once_and_recorded(session: Session, tmp_path: Path) -> None:
    chat = Chat(session, tmp_path / "storage", ScriptedExtractor())
    replies = chat.send("Bonjour")
    for _ in range(20):
        if chat.state == "submitted":
            break
        if chat.state in ("confirm_policy", "summary"):
            replies = chat.send("oui")
        elif chat.state == "describe":
            replies = chat.send("J'ai heurté un poteau hier vers 18h, aile avant enfoncée")
        elif chat.state == "attachments":
            replies = chat.send("pas de photo")
        else:
            key = next(k for k, q in texts.QUESTIONS.items() if q in replies[-1])
            replies = chat.send(ANSWERS[key])
    assert chat.state == "submitted"
    assert replies[-1] == texts.CSAT_QUESTION

    assert chat.send("4") == [texts.CSAT_THANKS]
    assert chat.claim.csat_score == 4
    # Une seule note : ensuite, un chiffre est traité comme un message ordinaire.
    assert chat.send("5") == [texts.ALREADY_SUBMITTED.format(number=chat.claim.claim_number)]
    assert chat.claim.csat_score == 4
    assert verify_chain(session).valid


# --- voie rapide ---------------------------------------------------------------------------


def test_fast_track_is_off_by_default(session: Session, tmp_path: Path) -> None:
    claim = Harness(session, tmp_path).declare(simple_single_vehicle(rng(40), "P"))
    assert latest(claim).category == TriageCategory.SIMPLE
    assert "fast_track" not in claim.flags


def test_fast_track_sends_next_steps_without_amount(session: Session, tmp_path: Path) -> None:
    harness = Harness(session, tmp_path, fast_track=True)
    claim = harness.declare(simple_single_vehicle(rng(41), "Q"))
    assert latest(claim).category == TriageCategory.SIMPLE
    assert "fast_track" in claim.flags
    outgoing = _agent_text(session, claim.id)
    assert MARKET.next_steps(claim.loss_type) in outgoing
    assert "FCFA" not in outgoing and "indemnit" not in outgoing.lower()
    events = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "claim.fast_tracked")
    ).all()
    assert [e.entity_id for e in events] == [claim.id]


def test_fast_track_never_applies_to_suspicious_claims(session: Session, tmp_path: Path) -> None:
    harness = Harness(session, tmp_path, fast_track=True)
    claim = harness.declare(fraud_certificate_mismatch(rng(42), "R"))
    assert latest(claim).category == TriageCategory.POTENTIAL_FRAUD
    assert "fast_track" not in claim.flags


def test_next_steps_fall_back_to_default() -> None:
    assert MARKET.next_steps(LossType.THEFT) == MARKET.next_steps(None)
    assert MARKET.next_steps(LossType.GLASS) != MARKET.next_steps(None)
    assert load_market("eu_fr").next_steps(LossType.COLLISION) is None  # pas de voie rapide


def test_pilot_switch_is_admin_only_and_audited(client: TestClient) -> None:
    assert client.get("/admin/pilot").json()["fast_track_enabled"] is False
    r = client.post("/admin/pilot", json={"fast_track_enabled": True, "reason": "lancement"})
    assert r.status_code == 200, r.text
    state = client.get("/admin/pilot").json()
    assert state["fast_track_enabled"] is True and state["fast_track_available"] is True
    assert state["updated_by"] == "local"
    with client.app.state.session_factory() as s:  # type: ignore[attr-defined]
        payloads = [
            e.payload for e in s.query(AuditEvent).filter(AuditEvent.action.like("pilot.%"))
        ]
    assert payloads == [{"reason": "lancement"}]  # le motif est gardé au journal

    # Un gestionnaire voit l'état mais ne peut pas basculer l'interrupteur.
    password = "Gestion-2026-pilote"  # noqa: S105
    created = client.post(
        "/admin/users",
        json={"email": "awa@test.ci", "full_name": "Awa", "password": password},
    )
    assert created.status_code == 201, created.text
    token = client.post("/auth/login", json={"email": "awa@test.ci", "password": password})
    headers = {"Authorization": f"Bearer {token.json()['token']}"}
    assert client.get("/admin/pilot", headers=headers).status_code == 200
    off = client.post("/admin/pilot", json={"fast_track_enabled": False}, headers=headers)
    assert off.status_code == 403
    assert client.get("/audit/verify", headers=headers).json()["valid"] is True


# --- suivi de l'assuré ---------------------------------------------------------------------


def _sms(client: TestClient, purpose: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = client.get("/sms", params={"phone": PHONE}).json()
    return [m for m in rows if m["purpose"] == purpose]


def _review(
    client: TestClient,
    claim_id: str,
    action: str,
    note: str | None = None,
    category: str | None = None,
) -> None:
    body = {"action": action, "note": note, "category": category}
    r = client.post(f"/claims/{claim_id}/review", json=body)
    assert r.status_code == 200, r.text


def test_insured_is_told_when_claim_is_handled_and_closed(client: TestClient) -> None:
    claim_id = declare_via_api(client)
    number = client.get(f"/claims/{claim_id}").json()["claim_number"]

    _review(client, claim_id, "approve")
    _review(client, claim_id, "approve")  # deuxième validation : pas de second SMS
    approved = _sms(client, "status_approved")
    assert len(approved) == 1 and number in approved[0]["text"]

    _review(client, claim_id, "reclassify", note="vu au téléphone", category="simple")
    sent = client.get("/sms", params={"phone": PHONE}).json()
    assert {m["purpose"] for m in sent} == {"ack", "status_approved"}  # reclasser : aucun SMS
    _review(client, claim_id, "close", note="réglé")
    closed = _sms(client, "status_closed")
    assert len(closed) == 1 and number in closed[0]["text"]
    # Rien d'interne dans les messages à l'assuré.
    for m in approved + closed:
        assert "complex" not in m["text"] and "réglé" not in m["text"]


def test_kpis_include_satisfaction(client: TestClient) -> None:
    declare_via_api(client)
    r = client.post("/dev/chat", json={"user": "t1", "text": "5", "phone": PHONE})
    assert r.json()["replies"] == [texts.CSAT_THANKS]
    kpi = client.get("/kpi").json()
    assert kpi["csat_responses"] == 1 and kpi["csat_average"] == 5.0
    assert kpi["csat_distribution"]["5"] == 1 and kpi["csat_response_rate"] == 1.0
    assert kpi["fast_tracked"] == 0


# --- droits des personnes ------------------------------------------------------------------


def test_export_then_erasure_after_closing(client: TestClient) -> None:
    claim_id = declare_via_api(client)
    number = client.get(f"/claims/{claim_id}").json()["claim_number"]

    export = client.post("/admin/privacy/export", json={"phone": "0700000001"})
    assert export.status_code == 200, export.text
    data = export.json()
    assert data["phone"] == PHONE
    assert [c["claim_number"] for c in data["claims"]] == [number]
    assert data["claims"][0]["description"] and data["claims"][0]["messages"]
    assert "fraud_score" not in str(data)  # évaluation interne non exportée
    assert data["policies"] == []  # contrats fictifs du pack : pas en base

    erase = {"phone": "0700000001", "reason": "demande écrite du 24/12"}
    refused = client.post("/admin/privacy/erase", json=erase)
    assert refused.status_code == 409 and number in refused.json()["detail"]

    _review(client, claim_id, "close", note="sans suite")
    r = client.post("/admin/privacy/erase", json=erase)
    assert r.status_code == 200, r.text
    assert r.json()["claims"] == 1 and r.json()["claim_numbers"] == [number]

    detail = client.get(f"/claims/{claim_id}").json()
    assert detail["anonymized_at"] and detail["description"] is None
    assert detail["location_text"] is None
    assert {line["content"] for line in detail["transcript"]} == {"[effacé]"}
    assert detail["claim_number"] == number and detail["triage_category"]  # statistiques
    assert client.get("/sms", params={"phone": PHONE}).json() == []
    assert client.get("/audit/verify").json()["valid"] is True


def test_invalid_phone_is_rejected(client: TestClient) -> None:
    assert client.post("/admin/privacy/export", json={"phone": "abc"}).status_code == 422


def test_purge_drafts_then_expired_claims(client: TestClient) -> None:
    claim_id = declare_via_api(client)
    draft = client.post("/dev/chat", json={"user": "t2", "text": "Bonjour", "phone": "0700000004"})
    draft_id = draft.json()["claim_id"]
    real_now = datetime.now(UTC)
    app: Any = client.app
    draft_days = MARKET.data_protection.draft_retention_days
    keep_days = MARKET.data_protection.retention_days

    app.state.now = lambda: real_now + timedelta(days=draft_days + 1)
    first = client.post("/admin/privacy/purge").json()
    assert first["claims"] == 1
    assert client.get(f"/claims/{draft_id}").json()["anonymized_at"]
    assert client.get(f"/claims/{claim_id}").json()["anonymized_at"] is None

    app.state.now = lambda: real_now + timedelta(days=keep_days + 1)
    second = client.post("/admin/privacy/purge").json()
    assert second["claims"] == 1
    assert client.get(f"/claims/{claim_id}").json()["anonymized_at"]
    assert client.post("/admin/privacy/purge").json()["claims"] == 0  # idempotent
    assert client.get("/audit/verify").json()["valid"] is True
