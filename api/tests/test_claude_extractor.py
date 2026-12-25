"""ClaudeExtractor avec un client simulé : forme de la requête et replis (aucun appel réseau)."""

import json
from datetime import date, time
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx

from claimpilot.core.extraction import ClaudeExtractor, ExtractionContext, RuleBasedExtractor

CTX = ExtractionContext(
    today=date(2026, 12, 25), timezone="Africa/Abidjan", pending_question="Où ?"
)


class FakeClient:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response = response
        self._error = error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return self._response


def _response(payload: dict[str, Any], stop_reason: str = "end_turn") -> Any:
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=json.dumps(payload)),
        ],
    )


def _extractor(client: FakeClient) -> ClaudeExtractor:
    return ClaudeExtractor(
        client,  # type: ignore[arg-type]
        model="claude-opus-5-5",
        effort="low",
        fallback=RuleBasedExtractor(),
    )


def test_request_shape_and_parsing() -> None:
    client = FakeClient(
        _response(
            {
                "occurred_date": "2026-12-24",
                "occurred_time": "18:30",
                "location_text": "Cocody",
                "has_injuries": False,
                "answer": None,
                "description": "Collision arrière avec un taxi.",
                "wants_human": False,
            }
        )
    )
    facts = _extractor(client).extract("hier 18h30 à Cocody, un taxi m'a tamponné", CTX)

    assert facts.occurred_date == date(2026, 12, 24)
    assert facts.occurred_time == time(18, 30)
    assert facts.location_text == "Cocody"
    assert facts.has_injuries is False

    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    user_text = call["messages"][0]["content"][0]["text"]
    assert "2026-12-25" in user_text and "<message_assure>" in user_text
    assert "temperature" not in call and "thinking" not in call


def test_invalid_fields_are_dropped() -> None:
    client = FakeClient(_response({"occurred_date": "pas une date", "location_text": "Abobo"}))
    facts = _extractor(client).extract("...", CTX)
    assert facts.occurred_date is None and facts.location_text == "Abobo"


def test_refusal_falls_back_to_rules() -> None:
    client = FakeClient(_response({}, stop_reason="refusal"))
    assert _extractor(client).extract("oui", CTX).answer == "yes"


def test_connection_error_falls_back_to_rules() -> None:
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api"))
    client = FakeClient(error=error)
    assert _extractor(client).extract("non", CTX).answer == "no"


def test_certificate_sends_image_and_skips_unsupported_types() -> None:
    client = FakeClient(
        _response({"policy_number": "CI-AUTO-0001", "vehicle_plate": "1234AB01"})
    )
    ext = _extractor(client)
    facts = ext.read_certificate(b"\xff\xd8", "image/jpeg")
    assert facts.policy_number == "CI-AUTO-0001"
    block = client.calls[0]["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"

    assert ext.read_certificate(b"%PDF", "application/pdf").found_facts() == set()
    assert len(client.calls) == 1
