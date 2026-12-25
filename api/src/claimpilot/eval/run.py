"""Banc d'évaluation : déroule chaque sinistre simulé dans le vrai parcours de conversation.

Chaque scénario passe par FnolEngine (questions, pièces, récapitulatif, déclaration) puis
par le triage, avec une vision simulée qui renvoie ce qu'un modèle « parfait » lirait.
On mesure ainsi l'extraction + les règles de couverture et de triage, pas la vision.

    uv run python -m claimpilot.eval.run                 # règles, gratuit, hors ligne
    uv run python -m claimpilot.eval.run -n 300 --seed 3
    uv run python -m claimpilot.eval.run --extractor claude   # appelle l'API : payant

Chaque scénario a sa propre copie de contrat (numéro et téléphone uniques) : la
fréquence de sinistres d'un contrat ne déborde pas d'un scénario à l'autre, alors que
les photos réutilisées entre dossiers restent détectées.
"""

import argparse
import json
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

from claimpilot.channels.base import InboundMedia, InboundMessage, MediaKind, NullTranscriber
from claimpilot.connectors.policy_source import MockPolicySource, PolicyRecord
from claimpilot.core import texts
from claimpilot.core.extraction import LOSS_TYPE_MENU, Extractor, RuleBasedExtractor
from claimpilot.core.fnol import FnolEngine
from claimpilot.core.triage import TriageService
from claimpilot.core.vision import (
    CertificateReading,
    DamageAssessment,
    PoliceReportReading,
)
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.eval.scenarios import POLICY_OF, TODAY, Scenario, generate
from claimpilot.markets.base import MarketConfig, load_market
from claimpilot.models import Channel, Claim
from claimpilot.storage import LocalFileStorage

NOW = datetime.combine(TODAY, time(10, 0), tzinfo=UTC)
MAX_TURNS = 30
CATEGORIES = ["simple", "complex", "priority", "potential_fraud"]


class ScenarioVision:
    """Renvoie les lectures attendues du scénario en cours (vision « parfaite »)."""

    model_version = "eval-perfect-vision"

    def __init__(self) -> None:
        self.current: Scenario | None = None

    def assess_damage(
        self, photos: Sequence[tuple[bytes, str]], description: str | None, market_hint: str
    ) -> DamageAssessment | None:
        return self.current.damage if self.current else None

    def read_certificate(self, data: bytes, mime_type: str) -> CertificateReading | None:
        return self.current.certificate if self.current else None

    def read_police_report(self, data: bytes, mime_type: str) -> PoliceReportReading | None:
        return self.current.report if self.current else None


@dataclass
class Outcome:
    scenario: Scenario
    completed: bool
    turns: int
    category: str | None
    coverage: str | None
    signals: list[str]
    note: str = ""

    @property
    def category_ok(self) -> bool:
        return self.category == self.scenario.expected_category

    @property
    def coverage_ok(self) -> bool:
        return self.coverage == self.scenario.expected_coverage


def eval_policies(market: MarketConfig, scenarios: list[Scenario]) -> dict[str, PolicyRecord]:
    """Une copie de contrat par scénario, indexée par l'id du scénario."""
    base = MockPolicySource.from_market(market)
    out: dict[str, PolicyRecord] = {}
    for i, s in enumerate(scenarios):
        template = base.find_by_number(POLICY_OF[s.policy_key])
        assert template is not None, POLICY_OF[s.policy_key]
        out[s.id] = template.model_copy(
            update={
                "policy_number": f"CI-EV{i:04d}-{template.policy_number[-4:]}",
                "holder_phone": f"+22507{i + 10:08d}",
            }
        )
    return out


def answer_for(question: str, s: Scenario) -> str:
    yes_no = {True: "oui", False: "non"}
    match question:
        case "occurred_date":
            return f"le {s.occurred:%d/%m/%Y}"
        case "location_text":
            return s.place
        case "has_injuries":
            return yes_no[s.injuries]
        case "third_party_involved":
            return yes_no[s.third_party]
        case "third_party_plate":
            return s.third_party_plate or "je ne connais pas la plaque"
        case "police_report":
            return yes_no[s.police_report]
        case "vehicle_drivable":
            return yes_no[s.drivable]
        case "loss_type":
            return str(LOSS_TYPE_MENU.index(s.loss_type) + 1)
    raise ValueError(question)


def _question_in(replies: list[str]) -> str | None:
    for reply in reversed(replies):
        for key, text in texts.QUESTIONS.items():
            if text in reply:  # aussi les relances « Je n'ai pas bien compris. … »
                return key
    return None


def run_scenario(
    engine: FnolEngine, session: Any, s: Scenario, sender: str, opening: str = "Bonjour"
) -> tuple[Claim | None, int, str]:
    counter = 0

    def send(text: str | None = None, media: list[InboundMedia] | None = None) -> Any:
        nonlocal counter
        counter += 1
        msg = InboundMessage(
            channel=Channel.WHATSAPP,
            sender_id=sender,
            external_message_id=f"wamid.{s.id}.{counter}",
            text=text,
            media=media or [],
        )
        result = engine.handle(msg)
        session.commit()
        return result

    result = send(opening)
    sent_attachments = False
    for _ in range(MAX_TURNS):
        state = result.state
        if state == "submitted":
            claim = session.get(Claim, result.claim_id) if result.claim_id else None
            return claim, counter, ""
        if state == "confirm_policy":
            result = send("oui")
        elif state == "describe":
            result = send(s.description)
        elif state == "questions":
            question = _question_in(result.replies)
            if question is None:
                return None, counter, f"question non reconnue : {result.replies[-1][:80]}"
            result = send(answer_for(question, s))
        elif state == "attachments":
            if not sent_attachments:
                sent_attachments = True
                media = [InboundMedia(MediaKind.IMAGE, "image/jpeg", p) for p in s.photos]
                media += [
                    InboundMedia(MediaKind.IMAGE, "image/jpeg", data, caption=caption)
                    for caption, data in s.documents
                ]
                if media:
                    result = send(media=media)
                    continue
            result = send("terminé" if (s.photos or s.documents) else "pas de photo")
        elif state == "summary":
            result = send("oui")
        else:
            return None, counter, f"état inattendu : {state}"
    return None, counter, "trop de tours"


def run(n: int, seed: int, extractor: Extractor) -> list[Outcome]:
    market = load_market("cima_ci")
    scenarios = generate(n, seed)
    policies = eval_policies(market, scenarios)
    source = MockPolicySource(market, list(policies.values()))
    vision = ScenarioVision()
    outcomes: list[Outcome] = []

    with tempfile.TemporaryDirectory(prefix="claimpilot-eval-") as tmp:
        db = make_engine(f"sqlite:///{Path(tmp) / 'eval.db'}")
        Base.metadata.create_all(db)
        factory = make_session_factory(db)
        storage = LocalFileStorage(Path(tmp) / "storage")
        try:
            for s in scenarios:
                vision.current = s
                with factory() as session:
                    triage = TriageService(
                        session,
                        market=market,
                        policy_source=source,
                        vision=vision,
                        storage=storage,
                        now=lambda: NOW,
                    )
                    engine = FnolEngine(
                        session,
                        market=market,
                        policy_source=source,
                        extractor=extractor,
                        storage=storage,
                        transcriber=NullTranscriber(),
                        now=lambda: NOW,
                        triage=triage,
                    )
                    sender = policies[s.id].holder_phone.lstrip("+")
                    claim, turns, note = run_scenario(engine, session, s, sender)
                    decision = (
                        max(claim.triage_decisions, key=lambda d: d.id)
                        if claim and claim.triage_decisions
                        else None
                    )
                    outcomes.append(
                        Outcome(
                            scenario=s,
                            completed=claim is not None,
                            turns=turns,
                            category=decision.category.value if decision else None,
                            coverage=(decision.coverage or {}).get("status") if decision else None,
                            signals=[sig["code"] for sig in decision.signals] if decision else [],
                            note=note,
                        )
                    )
        finally:
            db.dispose()
    return outcomes


def summarize(outcomes: list[Outcome]) -> dict[str, Any]:
    total = len(outcomes)
    fraud_expected = [o for o in outcomes if o.scenario.expected_category == "potential_fraud"]
    fraud_flagged = [o for o in outcomes if o.category == "potential_fraud"]
    true_pos = [o for o in fraud_expected if o.category == "potential_fraud"]
    confusion: dict[str, Counter[str]] = defaultdict(Counter)
    per_template: dict[str, list[bool]] = defaultdict(list)
    for o in outcomes:
        confusion[o.scenario.expected_category][o.category or "—"] += 1
        per_template[o.scenario.template].append(o.category_ok and o.coverage_ok)
    return {
        "total": total,
        "completed": sum(o.completed for o in outcomes),
        "category_accuracy": _ratio(sum(o.category_ok for o in outcomes), total),
        "coverage_accuracy": _ratio(sum(o.coverage_ok for o in outcomes), total),
        "fraud_recall": _ratio(len(true_pos), len(fraud_expected)),
        "fraud_precision": _ratio(len(true_pos), len(fraud_flagged)),
        "priority_recall": _ratio(
            sum(
                o.category == "priority"
                for o in outcomes
                if o.scenario.expected_category == "priority"
            ),
            sum(o.scenario.expected_category == "priority" for o in outcomes),
        ),
        "mean_turns": round(sum(o.turns for o in outcomes) / total, 1) if total else 0,
        "confusion": {k: dict(v) for k, v in sorted(confusion.items())},
        "per_template": {
            k: f"{sum(v)}/{len(v)}" for k, v in sorted(per_template.items())
        },
        "errors": [
            {
                "id": o.scenario.id,
                "template": o.scenario.template,
                "expected": [o.scenario.expected_category, o.scenario.expected_coverage],
                "got": [o.category, o.coverage],
                "signals": o.signals,
                "note": o.note,
            }
            for o in outcomes
            if not (o.category_ok and o.coverage_ok)
        ],
    }


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def print_report(report: dict[str, Any], max_errors: int = 15) -> None:
    print(f"Scénarios : {report['total']} (déclarés jusqu'au bout : {report['completed']})")
    print(f"Tours de conversation en moyenne : {report['mean_turns']}")
    print(f"Catégorie de triage juste : {_pct(report['category_accuracy'])}")
    print(f"Statut de couverture juste : {_pct(report['coverage_accuracy'])}")
    print(f"Blessés repérés (priorité) : {_pct(report['priority_recall'])}")
    print(
        f"Fraude : rappel {_pct(report['fraud_recall'])}, "
        f"précision {_pct(report['fraud_precision'])}"
    )
    print("\nMatrice de confusion (attendu → obtenu) :")
    header = "".ljust(16) + "".join(c[:10].ljust(12) for c in [*CATEGORIES, "—"])
    print(header)
    for expected in CATEGORIES:
        row = report["confusion"].get(expected, {})
        cells = "".join(str(row.get(c, 0)).ljust(12) for c in [*CATEGORIES, "—"])
        print(expected[:15].ljust(16) + cells)
    print("\nPar gabarit (catégorie et couverture justes) :")
    for template, score in report["per_template"].items():
        print(f"  {template.ljust(28)} {score}")
    errors = report["errors"]
    if errors:
        print(f"\nÉcarts ({len(errors)}, {min(len(errors), max_errors)} affichés) :")
        for e in errors[:max_errors]:
            print(
                f"  {e['id']} {e['template']}: attendu {e['expected']}, obtenu {e['got']} "
                f"{e['signals']} {e['note']}"
            )


def build_extractor(name: str) -> Extractor:
    if name == "rules":
        return RuleBasedExtractor()
    import anthropic

    from claimpilot.core.extraction import ClaudeExtractor
    from claimpilot.settings import get_settings

    settings = get_settings()
    return ClaudeExtractor(
        anthropic.Anthropic(),
        model=settings.anthropic_model,
        effort=settings.anthropic_effort,
        fallback=RuleBasedExtractor(),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Banc d'évaluation ClaimPilot (Côte d'Ivoire)")
    parser.add_argument("-n", type=int, default=150, help="nombre de scénarios (100 à 300)")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--extractor",
        choices=["rules", "claude"],
        default="rules",
        help="claude appelle l'API à chaque message : payant",
    )
    parser.add_argument("--json", type=Path, help="écrire le rapport complet dans ce fichier")
    parser.add_argument(
        "--min-category-accuracy",
        type=float,
        default=None,
        help="code de sortie 1 si la justesse de catégorie est inférieure (CI)",
    )
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    report = summarize(run(args.n, args.seed, build_extractor(args.extractor)))
    print_report(report)
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    threshold = args.min_category_accuracy
    if threshold is not None and (report["category_accuracy"] or 0) < threshold:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
