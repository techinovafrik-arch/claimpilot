import hashlib
import hmac
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from claimpilot.channels.base import MediaKind
from claimpilot.channels.whatsapp import parse_webhook, verify_signature
from claimpilot.core import texts
from claimpilot.main import create_app
from claimpilot.models import Claim
from claimpilot.settings import Settings

SECRET = "app-secret-de-test"  # noqa: S105 - valeur factice de test


class FakeWhatsApp:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_text(self, to: str, body: str) -> None:
        self.sent.append((to, body))

    def download_media(self, media_id: str) -> tuple[bytes, str]:
        return f"media:{media_id}".encode(), "image/jpeg"


def _payload(*messages: dict[str, Any]) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "PNID"},
                            "messages": list(messages),
                            "statuses": [{"id": "x", "status": "read"}],
                        },
                    }
                ],
            }
        ],
    }


def _text(mid: str, body: str, sender: str = "2250700000001") -> dict[str, Any]:
    return {"from": sender, "id": mid, "timestamp": "1", "type": "text", "text": {"body": body}}


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


# --- unitaires --------------------------------------------------------------------------


def test_verify_signature() -> None:
    body = b'{"a":1}'
    assert verify_signature(SECRET, body, _sign(body))
    assert not verify_signature(SECRET, body, _sign(b"autre"))
    assert not verify_signature(SECRET, body, None)
    assert not verify_signature(SECRET, body, "md5=abc")


def test_parse_webhook_message_types() -> None:
    payload = _payload(
        _text("m1", "Bonjour"),
        {
            "from": "225",
            "id": "m2",
            "type": "image",
            "image": {"id": "MEDIA1", "mime_type": "image/jpeg", "caption": "constat"},
        },
        {
            "from": "225",
            "id": "m3",
            "type": "location",
            "location": {"latitude": 5.3, "longitude": -4.0, "name": "Plateau"},
        },
        {
            "from": "225",
            "id": "m4",
            "type": "interactive",
            "interactive": {"type": "button_reply", "button_reply": {"id": "y", "title": "Oui"}},
        },
        {"from": "225", "id": "m5", "type": "sticker", "sticker": {"id": "S"}},
        {"id": "sans-expediteur", "type": "text", "text": {"body": "x"}},
    )
    parsed = parse_webhook(payload)
    assert [p.message_id for p in parsed] == ["m1", "m2", "m3", "m4", "m5"]
    assert parsed[0].text == "Bonjour"
    assert parsed[1].text is None and parsed[1].media[0].kind == MediaKind.IMAGE
    assert parsed[1].media[0].caption == "constat"
    assert (parsed[2].latitude, parsed[2].location_label) == (5.3, "Plateau")
    assert parsed[3].text == "Oui"
    assert parsed[4].text is None and parsed[4].media == []


def test_parse_ignores_non_message_changes() -> None:
    assert parse_webhook({"entry": [{"changes": [{"field": "account_update"}]}]}) == []
    assert parse_webhook({}) == []


# --- webhook ----------------------------------------------------------------------------


@pytest.fixture
def wa_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]  # jamais le .env local dans les tests
        market="cima_ci",
        database_url=f"sqlite:///{tmp_path / 'wa.db'}",
        storage_dir=tmp_path / "storage",
        whatsapp_verify_token=SecretStr("verif-123"),
        whatsapp_app_secret=SecretStr(SECRET),
    )


@pytest.fixture
def wa(wa_settings: Settings) -> Iterator[tuple[TestClient, FakeWhatsApp]]:
    fake = FakeWhatsApp()
    app = create_app(wa_settings)
    app.state.whatsapp_client = fake
    with TestClient(app) as client:
        yield client, fake


def _post(client: TestClient, payload: dict[str, Any], signature: str | None = None) -> Any:
    body = json.dumps(payload).encode()
    return client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "X-Hub-Signature-256": signature or _sign(body),
            "Content-Type": "application/json",
        },
    )


def test_subscription_verification(wa: tuple[TestClient, FakeWhatsApp]) -> None:
    client, _ = wa
    params = {"hub.mode": "subscribe", "hub.verify_token": "verif-123", "hub.challenge": "42"}
    ok = client.get("/webhooks/whatsapp", params=params)
    assert ok.status_code == 200 and ok.text == "42"
    bad = client.get("/webhooks/whatsapp", params={**params, "hub.verify_token": "faux"})
    assert bad.status_code == 403


def test_bad_signature_rejected(wa: tuple[TestClient, FakeWhatsApp]) -> None:
    client, fake = wa
    assert _post(client, _payload(_text("m1", "x")), "sha256=00").status_code == 401
    assert fake.sent == []


def test_webhook_refused_without_secret(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        assert _post(client, _payload(_text("m1", "x"))).status_code == 503


def test_blank_env_values_count_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`CLE=` vide dans .env ne doit jamais devenir un secret vide qu'on pourrait deviner."""
    for name in ("VERIFY_TOKEN", "APP_SECRET", "ACCESS_TOKEN", "PHONE_NUMBER_ID"):
        monkeypatch.setenv(f"CLAIMPILOT_WHATSAPP_{name}", "")
    monkeypatch.setenv("CLAIMPILOT_HANDLER_API_KEY", "  ")
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=f"sqlite:///{tmp_path / 'blank.db'}", storage_dir=tmp_path / "storage"
    )
    assert s.whatsapp_verify_token is None and s.whatsapp_app_secret is None
    assert s.whatsapp_access_token is None and s.whatsapp_phone_number_id is None
    assert s.handler_api_key is None
    with TestClient(create_app(s)) as client:
        params = {"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "42"}
        assert client.get("/webhooks/whatsapp", params=params).status_code == 403
        forged = hmac.new(b"", b"{}", hashlib.sha256).hexdigest()
        r = client.post(
            "/webhooks/whatsapp",
            content=b"{}",
            headers={"X-Hub-Signature-256": f"sha256={forged}"},
        )
        assert r.status_code == 503


def test_conversation_over_webhook(wa: tuple[TestClient, FakeWhatsApp]) -> None:
    client, fake = wa
    r = _post(client, _payload(_text("wamid.1", "Bonjour")))
    assert r.status_code == 200 and r.json() == {"received": 1}
    assert [to for to, _ in fake.sent] == ["2250700000001", "2250700000001"]
    assert "CI-AUTO-0001" in fake.sent[1][1]

    # Meta renvoie parfois le même message : aucune seconde réponse.
    _post(client, _payload(_text("wamid.1", "Bonjour")))
    assert len(fake.sent) == 2

    _post(client, _payload(_text("wamid.2", "oui")))
    assert fake.sent[-1][1] == texts.ASK_DESCRIPTION


def test_photo_over_webhook_is_downloaded_and_stored(
    wa: tuple[TestClient, FakeWhatsApp], wa_settings: Settings
) -> None:
    client, fake = wa
    _post(client, _payload(_text("w1", "Bonjour")))
    photo = {
        "from": "2250700000001",
        "id": "w2",
        "type": "image",
        "image": {"id": "MEDIA9", "mime_type": "image/jpeg"},
    }
    _post(client, _payload(photo))
    assert fake.sent[-1][1] == texts.PHOTO_RECEIVED.format(count=1)
    with client.app.state.session_factory() as s:  # type: ignore[attr-defined]
        claim = s.scalars(select(Claim)).one()
        key = claim.attachments[0].storage_key
    assert (wa_settings.storage_dir / key).read_bytes() == b"media:MEDIA9"
