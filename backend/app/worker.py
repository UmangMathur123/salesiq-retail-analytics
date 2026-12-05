"""Background Redis worker processing queued ingestion, training, and scoring jobs."""

import datetime as dt
import json
import time

from sqlalchemy import select

from app.core.logging import configure_logging, get_logger, run_id_ctx
from app.db.models import Job, JobStatus
from app.db.session import SyncSessionLocal, init_db_sync
from app.ml.pipeline import run_ml_pipeline
from app.pipeline.ingest import ingest_m5_dataset
from app.services.cache import pop_job_sync

configure_logging()
logger = get_logger(__name__)


def process_job(job_id: str) -> None:
    """Execute one queued Job atomically and update its status."""
    token = run_id_ctx.set(job_id)
    try:
        with SyncSessionLocal() as db:
            job = db.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
            if not job:
                logger.warning("job_not_found", job_id=job_id)
                return
            job.status = JobStatus.RUNNING
            job.updated_at = dt.datetime.now(dt.UTC)
            db.commit()

            params = job.parameters_json or {}
            try:
                if job.type in ("ingest", "replay", "ingest_and_score"):
                    ing = ingest_m5_dataset(
                        db,
                        max_day_num=params.get("max_day_num"),
                        run_type=job.type,
                    )
                    if job.type == "ingest":
                        result = {"data_version": ing.data_version, "series_count": ing.series_count}
                    else:
                        result = run_ml_pipeline(
                            db,
                            data_version=ing.data_version,
                            retrain=bool(params.get("retrain", False)),
                            auto_approve_if_first=False,
                        )
                elif job.type in ("train", "score"):
                    result = run_ml_pipeline(
                        db,
                        data_version="latest-db",
                        retrain=(job.type == "train"),
                        auto_approve_if_first=False,
                    )
                else:
                    raise ValueError(f"Unsupported job type: {job.type}")

                job.status = JobStatus.SUCCEEDED
                job.result_ref = json.dumps(result, default=str)
                job.updated_at = dt.datetime.now(dt.UTC)
                db.commit()
                logger.info("job_succeeded", job_id=job_id, type=job.type)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                job = db.execute(select(Job).where(Job.job_id == job_id)).scalar_one()
                job.status = JobStatus.FAILED
                job.error = str(exc)
                job.updated_at = dt.datetime.now(dt.UTC)
                db.commit()
                logger.error("job_failed", job_id=job_id, error=str(exc))
    finally:
        run_id_ctx.reset(token)


def main() -> None:
    """Run worker loop."""
    init_db_sync()
    logger.info("ssip_worker_started")
    while True:
        try:
            job_id = pop_job_sync(timeout=5)
            if job_id:
                process_job(job_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("worker_redis_retry", error=str(exc))
            time.sleep(3)


if __name__ == "__main__":
    main()
