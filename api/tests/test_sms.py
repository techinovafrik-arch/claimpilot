"""SMS (accusé de réception, canal de repli, relances) et menu USSD."""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_triage import ANSWERS, declare_via_api

from claimpilot.channels.sms import sms_segments, to_gsm7
from claimpilot.channels.ussd import DONE, INVALID, MAIN, NO_CLAIM
from claimpilot.core import texts
from claimpilot.main import create_app
from claimpilot.settings import Settings

PHONE = "+2250700000001"  # titulaire de CI-AUTO-0001 (tous risques)


def test_gsm7_conversion() -> None:
    assert to_gsm7("Reçu ✅ — fenêtre « ok »") == 'Recu - fenetre "ok"'
    assert to_gsm7("à é è ù Ç") == "à é è ù Ç"  # déjà dans l'alphabet GSM-7
    assert sms_segments("a" * 160) == 1
    assert sms_segments("a" * 161) == 2
    assert sms_segments("€" * 80) == 1 and sms_segments("€" * 81) == 2


def _sms(client: TestClient, phone: str = PHONE) -> list[dict[str, Any]]:
    r = client.get("/sms", params={"phone": phone})
    assert r.status_code == 200, r.text
    rows: list[dict[str, Any]] = r.json()
    return rows


def test_ack_sms_after_whatsapp_like_declaration(client: TestClient) -> None:
    claim_id = declare_via_api(client)
    number = client.get(f"/claims/{claim_id}").json()["claim_number"]
    acks = [m for m in _sms(client) if m["purpose"] == "ack"]
    assert len(acks) == 1
    ack = acks[0]
    assert number in ack["text"] and ack["status"] == "sent" and ack["claim_id"] == claim_id
    assert sms_segments(ack["text"]) == 1  # un seul SMS facturé
    assert "jamais de code" in ack["text"]


def say_sms(client: TestClient, text: str, msg_id: str | None = None) -> dict[str, Any]:
    r = client.post("/dev/sms", json={"from": "0700000001", "text": text, "id": msg_id})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def test_full_declaration_by_sms(client: TestClient) -> None:
    body = say_sms(client, "Bonjour")
    for _ in range(25):
        state = body["state"]
        if state == "submitted":
            break
        if state in ("confirm_policy", "summary"):
            body = say_sms(client, "oui")
        elif state == "describe":
            body = say_sms(client, "J'ai heurté un poteau hier vers 18h en évitant un gbaka")
        elif state == "attachments":
            body = say_sms(client, "pas de photo")
        else:
            key = next(k for k, q in texts.QUESTIONS.items() if q in body["replies"][-1])
            body = say_sms(client, ANSWERS[key])
    assert body["state"] == "submitted"

    claim = client.get(f"/claims/{body['claim_id']}").json()
    assert claim["channel"] == "sms" and claim["claim_number"]
    messages = _sms(client)
    assert not [m for m in messages if m["purpose"] == "ack"]  # confirmation déjà par SMS
    outbound = [m for m in messages if m["direction"] == "outbound"]
    assert outbound and all(m["purpose"] == "reply" for m in outbound)
    assert all(to_gsm7(m["text"]) == m["text"] for m in outbound)
    assert any(claim["claim_number"] in m["text"] for m in outbound)


def test_duplicate_inbound_sms_ignored(client: TestClient) -> None:
    first = say_sms(client, "Bonjour", msg_id="gw-1")
    again = say_sms(client, "Bonjour", msg_id="gw-1")
    assert first["replies"] and again == {
        "replies": [],
        "claim_id": None,
        "state": None,
        "duplicate": True,
    }


def test_invalid_sender_refused(client: TestClient) -> None:
    r = client.post("/dev/sms", json={"from": "123", "text": "Bonjour"})
    assert r.status_code == 422


def _ussd(client: TestClient, text: str, session_id: str = "s1") -> str:
    r = client.post("/dev/ussd", json={"session_id": session_id, "phone": PHONE, "text": text})
    assert r.status_code == 200, r.text
    reply: str = r.json()["reply"]
    assert len(reply) <= 182
    return reply


def test_ussd_menu_starts_sms_declaration(client: TestClient) -> None:
    assert _ussd(client, "") == "CON " + MAIN
    assert _ussd(client, "1").startswith("CON Type de sinistre")
    assert _ussd(client, "1*2").startswith("CON Y a-t-il des blessés")
    assert _ussd(client, "1*2*2").startswith("CON Le véhicule peut-il rouler")
    assert _ussd(client, "1*2*2*1") == "END " + DONE

    sms = _sms(client)
    assert sms and all(m["purpose"] == "reply" for m in sms)
    claim_id = sms[0]["claim_id"]
    claim = client.get(f"/claims/{claim_id}").json()
    assert claim["channel"] == "sms" and claim["loss_type"] == "theft"
    assert claim["has_injuries"] is False and claim["vehicle_drivable"] is True

    # La passerelle renvoie le dernier écran : pas de deuxième déclaration.
    assert _ussd(client, "1*2*2*1") == "END " + DONE
    assert len({m["claim_id"] for m in _sms(client)}) == 1

    # La suite se fait par SMS, sans reposer les questions du menu.
    body = say_sms(client, "oui")
    assert texts.QUESTIONS["loss_type"] not in "\n".join(body["replies"])


def test_ussd_invalid_and_status(client: TestClient) -> None:
    assert _ussd(client, "9") == "END " + INVALID
    assert _ussd(client, "1*8") == "END " + INVALID
    assert _ussd(client, "1*1*3") == "END " + INVALID
    assert _ussd(client, "2") == "END " + NO_CLAIM

    claim_id = declare_via_api(client)
    number = client.get(f"/claims/{claim_id}").json()["claim_number"]
    status = _ussd(client, "2")
    assert status.startswith(f"END Dossier {number}")
    assert "complex" not in status and "fraude" not in status  # jamais le triage interne


def test_reminder_sent_once_for_abandoned_declaration(client: TestClient) -> None:
    say_sms(client, "Bonjour")
    real_now = datetime.now(UTC)
    assert client.post("/admin/sms/reminders").json() == {"sent": 0}  # trop tôt

    client.app.state.now = lambda: real_now + timedelta(hours=25)  # type: ignore[attr-defined]
    assert client.post("/admin/sms/reminders").json() == {"sent": 1}
    assert client.post("/admin/sms/reminders").json() == {"sent": 0}  # une seule relance
    reminders = [m for m in _sms(client) if m["purpose"] == "reminder"]
    assert len(reminders) == 1 and "pas terminée" in reminders[0]["text"]

    client.app.state.now = lambda: real_now + timedelta(days=8)  # type: ignore[attr-defined]
    assert client.post("/admin/sms/reminders").json() == {"sent": 0}


# --- webhooks signés -------------------------------------------------------------------


def _signed(secret: str, payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, {"X-ClaimPilot-Signature": f"sha256={sig}", "Content-Type": "application/json"}


def test_sms_webhook_requires_secret(client: TestClient) -> None:
    r = client.post("/webhooks/sms", json={"from": PHONE, "text": "Bonjour"})
    assert r.status_code == 503


def test_signed_webhooks(settings: Settings) -> None:
    settings = settings.model_copy(update={"sms_webhook_secret": SecretStr("s3cret-passerelle")})
    secret = "s3cret-passerelle"
    with TestClient(create_app(settings), client=("203.0.113.9", 4000)) as client:
        body, headers = _signed(secret, {"from": PHONE, "text": "Bonjour", "id": "gw-9"})
        assert client.post("/webhooks/sms", content=body, headers=headers).status_code == 200

        bad = {**headers, "X-ClaimPilot-Signature": "sha256=" + "0" * 64}
        assert client.post("/webhooks/sms", content=body, headers=bad).status_code == 401

        body, headers = _signed(secret, {"session_id": "a", "phone": PHONE, "text": ""})
        r = client.post("/webhooks/ussd", content=body, headers=headers)
        assert r.status_code == 200 and r.text == "CON " + MAIN

        # Le simulateur du back-office n'est pas ouvert depuis l'extérieur.
        assert client.post("/dev/sms", json={"from": PHONE, "text": "x"}).status_code == 401
