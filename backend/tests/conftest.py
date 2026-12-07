from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import reconfigure_database
from app.core.storage import set_storage_root
from app.main import create_app


@pytest.fixture(scope="function")
def client(tmp_path: Path):
    """Isolated FastAPI TestClient backed by a fresh temporary SQLite DB and storage directory."""
    db_file = tmp_path / "test_app.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    set_storage_root(data_dir)
    reconfigure_database(f"sqlite:///{db_file}")

    app = create_app()
    with TestClient(app) as tc:
        yield tc
