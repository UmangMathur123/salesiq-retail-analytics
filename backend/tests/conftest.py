"""Pytest configuration and isolated test fixtures for SSIP."""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Ensure backend/ and scripts/ are importable
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

_TEST_BASE_DIR = Path(tempfile.mkdtemp(prefix="ssip_pytest_"))
_RAW_DIR = _TEST_BASE_DIR / "raw"
_PROC_DIR = _TEST_BASE_DIR / "processed"
_ART_DIR = _TEST_BASE_DIR / "artifacts"
_MLRUNS_DIR = _TEST_BASE_DIR / "mlruns"
_DB_FILE = _TEST_BASE_DIR / "test_ssip.db"

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_DB_FILE.as_posix()}"
os.environ["SYNC_DATABASE_URL"] = f"sqlite:///{_DB_FILE.as_posix()}"
os.environ["DATA_RAW_DIR"] = str(_RAW_DIR)
os.environ["DATA_PROCESSED_DIR"] = str(_PROC_DIR)
os.environ["ARTIFACTS_DIR"] = str(_ART_DIR)
os.environ["MLFLOW_TRACKING_URI"] = f"file:///{_MLRUNS_DIR.as_posix()}"
os.environ["REDIS_URL"] = "redis://127.0.0.1:6399/0"
os.environ["PREFECT_HOME"] = str(_TEST_BASE_DIR / "prefect")
os.environ["CSRF_ENABLED"] = "true"
os.environ["LOGIN_RATE_LIMIT_MAX"] = "25"


@pytest.fixture(scope="session")
def test_env_dir() -> Path:
    from app.core.config import get_settings

    get_settings.cache_clear()

    from generate_sample_m5 import generate_m5_sample

    generate_m5_sample(_RAW_DIR, num_days=240, seed=42)

    from app.db.session import SyncSessionLocal, init_db_sync
    from app.ml.pipeline import run_ml_pipeline
    from app.pipeline.ingest import ingest_m5_dataset
    from bootstrap import seed_default_inventory_advice, seed_users

    init_db_sync()
    with SyncSessionLocal() as db:
        seed_users(db)
        ing = ingest_m5_dataset(db, raw_dir=_RAW_DIR)
        run_ml_pipeline(db, data_version=ing.data_version, retrain=True, auto_approve_if_first=True)
        seed_default_inventory_advice(db)

    yield _TEST_BASE_DIR
    shutil.rmtree(_TEST_BASE_DIR, ignore_errors=True)


@pytest_asyncio.fixture
async def client(test_env_dir: Path):
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
