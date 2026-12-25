"""Contre un vrai Postgres (CI) : migrations et journal d'audit infalsifiable.

Ignoré sans CLAIMPILOT_TEST_POSTGRES_URL (ex. postgresql+psycopg://u:p@localhost/claimpilot).
La base est remise à zéro par le test : ne jamais pointer vers une base utile.
"""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from claimpilot.audit import append_event, verify_chain
from claimpilot.db import Base, make_engine, make_session_factory

PG_URL = os.environ.get("CLAIMPILOT_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="Postgres de test non configuré")


def test_migrations_and_append_only_audit() -> None:
    assert PG_URL is not None
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", PG_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    engine = make_engine(PG_URL)
    try:
        with engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []

        with make_session_factory(engine)() as s:
            for i in range(3):
                append_event(s, actor="test", action=f"evt.{i}", payload={"i": i})
            s.commit()
            for statement in (
                "UPDATE audit_events SET action = 'falsifie'",
                "DELETE FROM audit_events",
                "TRUNCATE audit_events",
            ):
                with pytest.raises(DBAPIError, match="ajout seul"):
                    s.execute(text(statement))
                s.rollback()
            result = verify_chain(s)
            assert result.valid and result.count == 3
    finally:
        engine.dispose()
        command.downgrade(cfg, "base")
