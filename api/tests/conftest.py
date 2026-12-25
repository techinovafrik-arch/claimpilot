from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.main import create_app
from claimpilot.settings import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]  # jamais le .env local dans les tests
        auto_create_schema=True,  # même quand un test simule un hébergement hors local-dev
        market="cima_ci",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        storage_dir=tmp_path / "storage",
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # Connexion directe depuis ce poste (comme le back-office local), sans clé.
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as c:
        yield c


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    Base.metadata.create_all(engine)
    s = make_session_factory(engine)()
    try:
        yield s
    finally:
        s.close()
        engine.dispose()
