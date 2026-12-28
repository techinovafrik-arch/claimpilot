"""Triage, signaux de fraude, revue gestionnaire, API du back-office et banc d'évaluation."""

import random
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from claimpilot.audit import verify_chain
from claimpilot.channels.base import NullTranscriber
from claimpilot.connectors.policy_source import MockPolicySource
from claimpilot.core import texts
from claimpilot.core.checks import Signal, fraud_score
from claimpilot.core.extraction import RuleBasedExtractor
from claimpilot.core.fnol import FnolEngine
from claimpilot.core.review import ReviewAction, ReviewError, review
from claimpilot.core.triage import TriageService
from claimpilot.core.vision import NullVision, Vision
from claimpilot.eval import run as bench
from claimpilot.eval.scenarios import (
    Scenario,
    fraud_certificate_mismatch,
    fraud_duplicate_photo,
    injury,
    simple_single_vehicle,
    third_party_no_report,
)
from claimpilot.main import create_app
from claimpilot.markets.base import load_market
from claimpilot.models import (
    Claim,
    ClaimStatus,
    Conversation,
    DecidedBy,
    MessageRole,
    PartyRole,
    TriageCategory,
    TriageDecision,
)
from claimpilot.settings import Settings
from claimpilot.storage import LocalFileStorage

MARKET = load_market("cima_ci")
SENDER = {"tous_risques": "2250700000001", "tiers": "2250700000004"}


class Harness:
    """Parcours complet (conversation + triage) sur les gabarits du banc d'évaluation."""

    def __init__(
        self,
        session: Session,
        tmp: Path,
        vision: Vision | None = None,
        fast_track: bool = False,
    ) -> None:
        self.session = session
        self.scenario_vision = bench.ScenarioVision()
        source = MockPolicySource.from_market(MARKET)
        storage = LocalFileStorage(tmp / "storage")
        self.triage = TriageService(
            session,
            market=MARKET,
            policy_source=source,
            vision=vision or self.scenario_vision,
            storage=storage,
            now=lambda: bench.NOW,
        )
        self.engine = FnolEngine(
            session,
            market=MARKET,
            policy_source=source,
            extractor=RuleBasedExtractor(),
            storage=storage,
            transcriber=NullTranscriber(),
            now=lambda: bench.NOW,
            triage=self.triage,
            fast_track=lambda: fast_track,
        )

    def declare(self, scenario: Scenario, sender: str = SENDER["tous_risques"]) -> Claim:
        self.scenario_vision.current = scenario
        claim, _, note = bench.run_scenario(
            self.engine, self.session, scenario, sender, opening="nouvelle déclaration"
        )
        assert claim is not None, note
        return claim


def rng(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311


def latest(claim: Claim) -> TriageDecision:
    return max(claim.triage_decisions, key=lambda d: d.id)


@pytest.fixture
def harness(session: Session, tmp_path: Path) -> Harness:
    return Harness(session, tmp_path)


def test_fraud_score_combines_signals() -> None:
    assert fraud_score([]) == 0.0
    assert fraud_score([Signal("a", 0.5, ""), Signal("b", 0.5, "")]) == 0.75


def test_simple_claim_is_triaged_and_audited(harness: Harness, session: Session) -> None:
    claim = harness.declare(simple_single_vehicle(rng(1), "A"))
    decision = latest(claim)
    assert decision.category == TriageCategory.SIMPLE
    assert claim.status == ClaimStatus.TRIAGED
    assert decision.decided_by == DecidedBy.AI
    assert decision.model_version == "eval-perfect-vision"
    assert decision.coverage["status"] == "covered"
    assert decision.estimated_amount_minor is not None
    assert claim.estimated_amount_minor == decision.estimated_amount_minor
    assert decision.payable_minor == decision.estimated_amount_minor - 50_000  # franchise
    assert verify_chain(session).valid


def test_injury_is_priority_and_escalated(harness: Harness) -> None:
    claim = harness.declare(replace(injury(rng(2), "B"), policy_key="tous_risques"))
    assert latest(claim).category == TriageCategory.PRIORITY
    assert claim.status == ClaimStatus.ESCALATED


def test_third_party_without_report_and_unknown_plate(harness: Harness) -> None:
    claim = harness.declare(replace(third_party_no_report(rng(3), "C"), third_party_plate=None))
    assert claim.third_party_involved is True
    assert not any(p.vehicle_plate for p in claim.parties if p.role == PartyRole.THIRD_PARTY)
    decision = latest(claim)
    assert decision.category == TriageCategory.COMPLEX
    assert any("responsabilité" in r for r in decision.reasons)
    assert "accident_report" in decision.coverage["missing_documents"]


def test_certificate_mismatch_is_potential_fraud(harness: Harness) -> None:
    claim = harness.declare(fraud_certificate_mismatch(rng(5), "E"))
    decision = latest(claim)
    assert decision.category == TriageCategory.POTENTIAL_FRAUD
    codes = {s["code"] for s in decision.signals}
    assert {"certificate_policy_mismatch", "certificate_plate_mismatch"} <= codes
    assert claim.status == ClaimStatus.ESCALATED
    # Le relevé de l'attestation est gardé : pas de nouvelle lecture au prochain triage.
    cert = next(a for a in claim.attachments if a.kind.value == "insurance_certificate")
    assert (cert.metadata_json or {})["certificate"]["policy_number"] == "CI-AUTO-0099"


def test_reused_photo_is_detected_across_claims(harness: Harness) -> None:
    first = simple_single_vehicle(rng(6), "F")
    harness.declare(first)
    claim = harness.declare(fraud_duplicate_photo(rng(7), "G", first.photos[0]), SENDER["tiers"])
    assert "duplicate_attachment" in {s["code"] for s in latest(claim).signals}


def test_second_claim_on_same_policy_adds_frequency_signal(harness: Harness) -> None:
    harness.declare(simple_single_vehicle(rng(8), "H"))
    claim = harness.declare(simple_single_vehicle(rng(9), "I"))
    assert [s["code"] for s in latest(claim).signals] == ["frequent_claims"]
    assert latest(claim).category == TriageCategory.SIMPLE  # 0,1 : sous le seuil de revue


def test_without_vision_claims_go_to_handlers(session: Session, tmp_path: Path) -> None:
    harness = Harness(session, tmp_path, vision=NullVision())
    claim = harness.declare(simple_single_vehicle(rng(10), "J"))
    decision = latest(claim)
    assert decision.category == TriageCategory.COMPLEX
    assert decision.decided_by == DecidedBy.RULES
    assert decision.model_version is None
    assert any("non évalués" in r for r in decision.reasons)


def test_triage_is_never_told_to_the_insured(harness: Harness, session: Session) -> None:
    claim = harness.declare(fraud_certificate_mismatch(rng(11), "K"))
    conv = session.scalars(select(Conversation).where(Conversation.claim_id == claim.id)).one()
    outgoing = " ".join(m.content for m in conv.messages if m.role == MessageRole.AGENT)
    assert "fraud" not in outgoing.lower() and "signal" not in outgoing.lower()
    assert texts.SUBMITTED.format(number=claim.claim_number) in outgoing


# --- revue gestionnaire -----------------------------------------------------------------


def test_review_approve_reclassify_close(harness: Harness, session: Session) -> None:
    claim = harness.declare(simple_single_vehicle(rng(12), "L"))
    auto = latest(claim)
    now = bench.NOW

    approved = review(session, claim, handler="Awa K.", action=ReviewAction.APPROVE, now=now)
    assert approved.decided_by == DecidedBy.HUMAN
    assert approved.category == auto.category and approved.coverage == auto.coverage
    assert claim.reviewed_by == "Awa K." and claim.reviewed_at is not None

    with pytest.raises(ReviewError, match="commentaire"):
        review(
            session, claim, handler="Awa K.", action=ReviewAction.RECLASSIFY,
            category=TriageCategory.COMPLEX, now=now,
        )
    moved = review(
        session, claim, handler="Awa K.", action=ReviewAction.RECLASSIFY,
        category=TriageCategory.POTENTIAL_FRAUD, note="Photos floues", now=now,
    )
    assert moved.category == TriageCategory.POTENTIAL_FRAUD
    assert claim.status.value == "escalated"

    review(
        session, claim, handler="Awa K.", action=ReviewAction.CLOSE,
        note="Doublon d'un autre dossier", now=now,
    )
    assert claim.status == ClaimStatus.CLOSED
    with pytest.raises(ReviewError, match="clôturé"):
        review(session, claim, handler="Awa K.", action=ReviewAction.APPROVE, now=now)
    assert harness.triage.run(claim) is None  # un dossier clôturé n'est plus re-trié
    assert verify_chain(session).valid


# --- API ---------------------------------------------------------------------------------

ANSWERS = {
    "occurred_date": "hier",
    "location_text": "Cocody Angré",
    "has_injuries": "non",
    "third_party_involved": "non",
    "police_report": "non",
    "vehicle_drivable": "oui",
    "loss_type": "1",
}


def declare_via_api(client: TestClient) -> str:
    def say(text: str) -> dict[str, Any]:
        r = client.post("/dev/chat", json={"user": "t1", "text": text, "phone": "+2250700000001"})
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        return body

    body = say("Bonjour")
    for _ in range(20):
        state = body["state"]
        if state == "submitted":
            return str(body["claim_id"])
        if state in ("confirm_policy", "summary"):
            body = say("oui")
        elif state == "describe":
            body = say("J'ai heurté un poteau hier vers 18h en évitant un gbaka")
        elif state == "attachments":
            body = say("pas de photo")
        else:
            key = next(k for k, q in texts.QUESTIONS.items() if q in body["replies"][-1])
            body = say(ANSWERS[key])
    raise AssertionError(body)


def test_api_queue_detail_review_and_retriage(client: TestClient) -> None:
    claim_id = declare_via_api(client)

    queue = client.get("/claims", params={"view": "queue"}).json()
    assert [c["id"] for c in queue] == [claim_id]
    assert queue[0]["triage_category"] == "complex"  # pas de photo : vu par un gestionnaire
    assert queue[0]["loss_type"] == "collision"
    assert client.get("/claims", params={"category": "simple"}).json() == []

    detail = client.get(f"/claims/{claim_id}").json()
    assert detail["currency"] == "XOF"
    assert [d["decided_by"] for d in detail["decisions"]] == ["rules"]

    url = f"/claims/{claim_id}/review"
    body = {"handler": "Awa K.", "action": "reclassify", "category": "simple"}
    assert client.post(url, json=body).status_code == 409  # commentaire obligatoire
    r = client.post(url, json={**body, "note": "Rayure légère, vue en appel vidéo"})
    assert r.status_code == 200 and r.json()["decided_by"] == "human"
    assert client.get("/claims", params={"view": "queue"}).json()[0]["reviewed_by"] == "Awa K."

    r = client.post(f"/claims/{claim_id}/triage")
    assert r.status_code == 200 and r.json()["decided_by"] == "rules"
    assert client.get("/claims").json()[0]["reviewed_by"] is None  # à revalider

    closed = client.post(
        f"/claims/{claim_id}/review",
        json={"handler": "Awa K.", "action": "close", "note": "Réparation réglée"},
    )
    assert closed.status_code == 200, closed.text
    assert client.get("/claims", params={"view": "queue"}).json() == []  # sort de la file
    asked = client.get("/claims", params={"view": "queue", "status": "closed"}).json()
    assert [c["id"] for c in asked] == [claim_id]  # statut demandé explicitement
    assert [c["id"] for c in client.get("/claims").json()] == [claim_id]  # reste dans « Toutes »

    missing = client.post("/claims/nope/review", json={"handler": "x", "action": "approve"})
    assert missing.status_code == 404
    assert client.get("/audit/verify").json()["valid"] is True


@pytest.fixture
def keyed_client(settings: Settings) -> Iterator[TestClient]:
    keyed = settings.model_copy(update={"handler_api_key": SecretStr("cle-de-test")})
    with TestClient(create_app(keyed)) as c:
        yield c


def test_handler_actions_require_the_key_when_configured(keyed_client: TestClient) -> None:
    body = {"handler": "x", "action": "approve"}
    assert keyed_client.post("/claims/x/review", json=body).status_code == 401
    wrong = {"X-Handler-Key": "mauvaise"}
    assert keyed_client.post("/claims/x/review", json=body, headers=wrong).status_code == 401
    good = {"X-Handler-Key": "cle-de-test"}
    assert keyed_client.post("/claims/x/review", json=body, headers=good).status_code == 404


@pytest.mark.parametrize(
    ("client_host", "headers"),
    [
        ("127.0.0.1", {"X-Forwarded-For": "160.154.1.1"}),  # arrivé par un tunnel / proxy
        ("127.0.0.1", {"Cf-Connecting-Ip": "160.154.1.1"}),  # tunnel Cloudflare
        ("192.168.1.20", {}),  # autre machine du réseau
    ],
)
def test_without_key_only_direct_local_access(
    settings: Settings, client_host: str, headers: dict[str, str]
) -> None:
    with TestClient(create_app(settings), client=(client_host, 50000)) as c:
        for method, path in [
            ("GET", "/claims"),
            ("GET", "/claims/x"),
            ("GET", "/policies/lookup?phone=%2B2250700000001"),
            ("GET", "/audit/verify"),
            ("POST", "/claims/x/triage"),
        ]:
            assert c.request(method, path, headers=headers).status_code == 401, path
        r = c.post("/dev/chat", json={"user": "u", "text": "Bonjour"}, headers=headers)
        assert r.status_code == 401
        assert c.get("/health", headers=headers).status_code == 200  # reste public


def test_key_opens_read_routes_from_anywhere(keyed_client: TestClient) -> None:
    assert keyed_client.get("/claims").status_code == 401
    ok = keyed_client.get("/claims", headers={"X-Handler-Key": "cle-de-test"})
    assert ok.status_code == 200


def test_access_log_hides_the_verify_token() -> None:
    import logging

    from claimpilot.main import RedactSecretsFilter

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s"',
        ("1.2.3.4", "GET", "/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=secret"
         "&hub.challenge=1&hub_verify_token=secret"), None,
    )
    RedactSecretsFilter().filter(record)
    assert "secret" not in record.getMessage()
    assert "hub.verify_token=***" in record.getMessage()


def test_handler_actions_refused_outside_local_dev_without_key(settings: Settings) -> None:
    prod = settings.model_copy(update={"hosting_region": "ci-abidjan"})
    with TestClient(create_app(prod)) as c:
        assert c.post("/claims/x/triage").status_code == 503


# --- banc d'évaluation -------------------------------------------------------------------


def test_bench_smoke() -> None:
    report = bench.summarize(bench.run(60, 1, RuleBasedExtractor()))
    assert report["completed"] == 60
    assert report["category_accuracy"] == 1.0
    assert report["coverage_accuracy"] == 1.0
    assert report["errors"] == []
