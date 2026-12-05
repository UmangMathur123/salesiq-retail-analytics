"""Prefect-orchestrated data ingestion and batch scoring flow (FR-08, Sec 9.3)."""

from pathlib import Path

from app.core.logging import get_logger
from app.db.session import SyncSessionLocal
from app.pipeline.ingest import IngestionResult, ingest_m5_dataset
from prefect import flow, task

logger = get_logger(__name__)


@task(name="ingest-and-validate-m5", retries=0)
def ingest_task(raw_dir: str | None = None, max_day_num: int | None = None) -> IngestionResult:
    """Run strict validation + idempotent ingestion inside a DB session."""
    with SyncSessionLocal() as db:
        return ingest_m5_dataset(
            db,
            raw_dir=Path(raw_dir) if raw_dir else None,
            max_day_num=max_day_num,
            run_type="replay" if max_day_num else "ingest",
        )


@flow(name="ssip-daily-pipeline")
def daily_pipeline_flow(
    raw_dir: str | None = None,
    max_day_num: int | None = None,
    retrain: bool = False,
) -> dict:
    """Orchestrate ingestion, validation, and scoring/training (never auto-promotes models)."""
    ingest_res = ingest_task(raw_dir=raw_dir, max_day_num=max_day_num)
    from app.ml.pipeline import run_ml_pipeline

    with SyncSessionLocal() as db:
        ml_summary = run_ml_pipeline(
            db,
            data_version=ingest_res.data_version,
            retrain=retrain,
            auto_approve_if_first=False,
        )
    return {
        "data_version": ingest_res.data_version,
        "series_count": ingest_res.series_count,
        "ml_summary": ml_summary,
    }
