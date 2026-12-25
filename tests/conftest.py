import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent.parent))

import config
import data.database as database


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Tests use a throwaway database and simulation mode, whatever .env says."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "BROKER_MODE", config.SIMULATION)
    monkeypatch.setattr(config, "SIMULATED_COST_PER_SIDE", 0.0)
    database.init_db()
