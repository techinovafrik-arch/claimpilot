"""Base de démonstration : données cohérentes, indicateurs plausibles, garde-fous."""

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from claimpilot.audit import verify_chain
from claimpilot.auth import create_user, login
from claimpilot.cli import main
from claimpilot.connectors.policy_import import DbPolicySource
from claimpilot.core.kpi import compute_kpis
from claimpilot.core.pilot import fast_track_enabled
from claimpilot.core.review import latest_decision
from claimpilot.core.triage import TriageService
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.demo import (
    DEMO_ADMIN_EMAIL,
    DemoError,
    StoredDemoVision,
    placeholder_photo,
    seed_demo,
)
from claimpilot.markets.base import load_market
from claimpilot.models import Claim, ClaimStatus, Policy, User, UserRole
from claimpilot.settings import Settings
from claimpilot.storage import LocalFileStorage

MARKET = load_market("cima_ci")
DAY = date(2027, 2, 10)  # une démo après l'échéance des contrats fictifs du market pack
NOW = datetime(2027, 2, 10, 9, 0, tzinfo=UTC)


def test_seed_demo_builds_a_consistent_story(session: Session, tmp_path: Path) -> None:
    summary = seed_demo(
        session,
        market=MARKET,
        storage=LocalFileStorage(tmp_path / "storage"),
        today=DAY,
        now=NOW,
        admin_password="demo-assureur-2027",
    )
    claims = session.query(Claim).all()
    assert all(c.submitted_at is None or c.submitted_at.replace(tzinfo=UTC) <= NOW for c in claims)
    declared = [c for c in claims if c.submitted_at is not None]
    assert all(re.fullmatch(r"CI-AUTO-\d{4}", c.policy_number or "") for c in declared)
    assert summary.claims == 32 and summary.pending >= 1 and summary.drafts == 3
    assert login(session, DEMO_ADMIN_EMAIL, "demo-assureur-2027", NOW).user.role == UserRole.ADMIN
    assert session.query(User).count() == 4  # + les trois gestionnaires fictifs
    assert verify_chain(session).valid
    assert fast_track_enabled(session)

    statuses = {c.status for c in session.query(Claim)}
    assert {ClaimStatus.CLOSED, ClaimStatus.TRIAGED, ClaimStatus.ESCALATED} <= statuses

    now = datetime.combine(DAY, datetime.min.time(), tzinfo=UTC) + timedelta(hours=18)
    k = compute_kpis(session, now=now, days=30, timezone=MARKET.timezone)
    assert k.submitted == 32 and k.abandoned == 3
    assert k.median_minutes_to_declare is not None and 2 < k.median_minutes_to_declare < 30
    assert k.median_hours_to_review is not None and k.median_hours_to_review < 24
    assert k.csat_average is not None and k.fast_tracked >= 1
    assert set(k.by_category) >= {"simple", "complex", "potential_fraud", "priority"}

    # Le contrat utilisé en direct est en vigueur le jour de la démo.
    live = session.query(Policy).filter(Policy.policy_number == "CI-AUTO-0001").one()
    assert live.start_date <= DAY <= live.end_date

    # Une plaque = un contrat : l'identification par plaque aboutit.
    plates = [p.vehicle_plate for p in session.query(Policy)]
    assert len(set(plates)) == len(plates)

    with pytest.raises(DemoError, match="déjà des dossiers"):
        seed_demo(session, market=MARKET, storage=LocalFileStorage(tmp_path / "s2"), today=DAY)


def test_retriage_keeps_the_demo_story(tmp_path: Path) -> None:
    """« Relancer le triage » dans l'API de démo redonne la catégorie préparée."""
    db = make_engine(f"sqlite:///{tmp_path / 'demo.db'}")
    Base.metadata.create_all(db)
    factory = make_session_factory(db)
    storage = LocalFileStorage(tmp_path / "storage-demo")
    with factory() as session:
        seed_demo(session, market=MARKET, storage=storage, today=DAY, now=NOW)
        triage = TriageService(
            session,
            market=MARKET,
            policy_source=DbPolicySource(factory, MARKET),
            vision=StoredDemoVision(storage),
            storage=storage,
            now=lambda: NOW,
        )
        changed = {}
        checked = 0
        for claim in session.query(Claim).filter(Claim.submitted_at.is_not(None)):
            first = min(claim.triage_decisions, key=lambda d: d.id)
            again = triage.run(claim)
            if again is None:  # clôturé : pas de nouveau triage
                continue
            checked += 1
            if again.category != first.category:
                changed[claim.claim_number] = (first.category, again.category, again.reasons)
            assert latest_decision(claim) is again
        session.rollback()
        assert checked >= 10
        assert changed == {}
    db.dispose()


def test_seed_demo_refuses_a_database_with_accounts(session: Session, tmp_path: Path) -> None:
    create_user(
        session,
        email=DEMO_ADMIN_EMAIL,
        full_name="Démo",
        password="demo-assureur-2027",
        role=UserRole.ADMIN,
        created_by="test",
    )
    with pytest.raises(DemoError, match="déjà des comptes"):
        seed_demo(session, market=MARKET, storage=LocalFileStorage(tmp_path / "s"), today=DAY)


def test_cli_refuses_a_non_demo_storage_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=f"sqlite:///{tmp_path / 'demo.db'}",
        storage_dir=tmp_path / "storage",
    )
    assert main(["seed-demo"], settings) == 1
    assert "CLAIMPILOT_STORAGE_DIR" in capsys.readouterr().err
    assert not (tmp_path / "storage").exists() and not (tmp_path / "demo.db").exists()


def test_placeholder_photos_are_valid_and_distinct() -> None:
    a, b = placeholder_photo("a"), placeholder_photo("b")
    assert a.startswith(b"\x89PNG\r\n\x1a\n") and a != b
    assert placeholder_photo("a") == a  # même graine, même image (doublons détectables)


def test_cli_refuses_a_non_demo_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=f"sqlite:///{tmp_path / 'claimpilot.db'}",
        storage_dir=tmp_path / "storage",
    )
    assert main(["seed-demo"], settings) == 1
    assert "Refusé" in capsys.readouterr().err
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as s:
        assert s.query(Claim).count() == 0
