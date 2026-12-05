"""MLOps routes: pipeline triggers, job status, model registry, promote/rollback, health (FR-23..25)."""

import datetime as dt
import json

import numpy as np
from app.api.deps import get_current_user, require_roles
from app.api.errors import APIError
from app.api.schemas import PipelineRunRequest
from app.core.config import get_settings
from app.db.models import Job, JobStatus, ModelStage, ModelVersion, PipelineRun, User, UserRole
from app.db.session import SyncSessionLocal, get_db
from app.ml.pipeline import load_panel_from_db, score_live_model
from app.services.audit import record_audit
from app.services.cache import cache_service
from fastapi import APIRouter, Depends, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["mlops-and-health"])


@router.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict:
    """Service health endpoint checking DB and Redis availability (NFR-16)."""
    db_ok = False
    try:
        await db.execute(select(1))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False

    redis_ok = await cache_service.ping()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "up" if db_ok else "down",
        "redis": "up" if redis_ok else "down",
        "timestamp": dt.datetime.now(dt.UTC).isoformat(),
    }


@router.post("/pipeline-runs", status_code=status.HTTP_202_ACCEPTED)
async def trigger_pipeline_run(
    payload: PipelineRunRequest,
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Queue a pipeline run via Redis worker; fails cleanly if Redis is down (NFR-04)."""
    job = Job(
        workspace_id=admin.workspace_id,
        user_id=admin.user_id,
        type=payload.type,
        status=JobStatus.QUEUED,
        parameters_json=payload.model_dump(),
    )
    db.add(job)
    await db.flush()

    queued = await cache_service.enqueue_job(job.job_id)
    if not queued:
        await db.rollback()
        raise APIError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "queue_unavailable",
            "Redis job queue is currently unavailable; new background tasks cannot be queued.",
        )

    await record_audit(
        db,
        workspace_id=admin.workspace_id,
        user_id=admin.user_id,
        action="pipeline_run_queued",
        target=job.job_id,
        details=payload.model_dump(),
    )
    await db.commit()
    return {"job_id": job.job_id, "status": job.status.value}


@router.get("/jobs/{job_id}")
async def get_job_status(
    job_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return status of a queued or completed background job."""
    job = (
        await db.execute(select(Job).where(Job.job_id == job_id, Job.workspace_id == user.workspace_id))
    ).scalar_one_or_none()
    if not job:
        raise APIError(status.HTTP_404_NOT_FOUND, "job_not_found", "Job not found.")
    return {
        "job_id": job.job_id,
        "type": job.type,
        "status": job.status.value,
        "parameters": job.parameters_json,
        "result_ref": job.result_ref,
        "error": job.error,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


@router.get("/models")
async def list_models(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List registered model versions, metrics, gate status, and recent pipeline runs."""
    ws = user.workspace_id
    models = (
        (
            await db.execute(
                select(ModelVersion).where(ModelVersion.workspace_id == ws).order_by(desc(ModelVersion.created_at))
            )
        )
        .scalars()
        .all()
    )
    runs = (
        (
            await db.execute(
                select(PipelineRun)
                .where(PipelineRun.workspace_id == ws)
                .order_by(desc(PipelineRun.started_at))
                .limit(15)
            )
        )
        .scalars()
        .all()
    )

    return {
        "models": [
            {
                "model_version": m.model_version,
                "run_id": m.run_id,
                "model_family": m.model_family,
                "mlflow_ref": m.mlflow_ref,
                "data_version": m.data_version,
                "metrics": m.metrics_json,
                "stage": m.stage.value,
                "gate_passed": m.gate_passed,
                "approved_by": m.approved_by,
                "created_at": m.created_at.isoformat(),
            }
            for m in models
        ],
        "pipeline_runs": [
            {
                "run_id": r.run_id,
                "type": r.type,
                "status": r.status,
                "data_version": r.data_version,
                "summary": r.summary_json,
                "error_message": r.error_message,
                "started_at": r.started_at.isoformat(),
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
            for r in runs
        ],
    }


def _rescore_sync(model_version_id: str) -> str:
    """Re-score live forecasts synchronously for a newly promoted/rolled-back model."""
    settings = get_settings()
    with SyncSessionLocal() as sdb:
        mv = sdb.execute(select(ModelVersion).where(ModelVersion.model_version == model_version_id)).scalar_one()
        panel = load_panel_from_db(sdb, workspace_id=mv.workspace_id)
        res_path = settings.artifacts_path / f"{mv.model_version}_residuals.json"
        res_arr = (
            np.asarray(json.loads(res_path.read_text(encoding="utf-8")), dtype=float)
            if res_path.exists()
            else np.array([0.0], dtype=float)
        )
        return score_live_model(sdb, panel, mv, res_arr, mv.data_version or "unknown")


@router.post("/models/{version}/promote")
async def promote_model(
    version: str,
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Approve and promote a candidate model that passed the evaluation gate (FR-24, Sec 6.4)."""
    ws = admin.workspace_id
    target = (
        await db.execute(
            select(ModelVersion).where(ModelVersion.model_version == version, ModelVersion.workspace_id == ws)
        )
    ).scalar_one_or_none()
    if not target:
        raise APIError(status.HTTP_404_NOT_FOUND, "model_not_found", "Model version not found.")
    if not target.gate_passed:
        raise APIError(
            status.HTTP_400_BAD_REQUEST,
            "gate_not_passed",
            "Model cannot be promoted because it did not pass the evaluation gate.",
        )

    current_live = (
        (
            await db.execute(
                select(ModelVersion).where(ModelVersion.workspace_id == ws, ModelVersion.stage == ModelStage.PRODUCTION)
            )
        )
        .scalars()
        .all()
    )
    for prev in current_live:
        if prev.model_version != target.model_version:
            prev.stage = ModelStage.ARCHIVED

    target.stage = ModelStage.PRODUCTION
    target.approved_by = admin.user_id
    await record_audit(
        db,
        workspace_id=ws,
        user_id=admin.user_id,
        action="model_promoted",
        target=target.model_version,
        details={"previous": [p.model_version for p in current_live]},
    )
    await db.commit()

    forecast_run_id = _rescore_sync(target.model_version)
    return {
        "model_version": target.model_version,
        "stage": target.stage.value,
        "approved_by": admin.user_id,
        "forecast_run_id": forecast_run_id,
    }


@router.post("/models/{version}/rollback")
async def rollback_model(
    version: str,
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Roll back production to a previously archived/approved model version (FR-24)."""
    ws = admin.workspace_id
    target = (
        await db.execute(
            select(ModelVersion).where(ModelVersion.model_version == version, ModelVersion.workspace_id == ws)
        )
    ).scalar_one_or_none()
    if not target:
        raise APIError(status.HTTP_404_NOT_FOUND, "model_not_found", "Model version not found.")

    current_live = (
        (
            await db.execute(
                select(ModelVersion).where(ModelVersion.workspace_id == ws, ModelVersion.stage == ModelStage.PRODUCTION)
            )
        )
        .scalars()
        .all()
    )
    for prev in current_live:
        if prev.model_version != target.model_version:
            prev.stage = ModelStage.ARCHIVED

    target.stage = ModelStage.PRODUCTION
    target.approved_by = admin.user_id
    await record_audit(
        db,
        workspace_id=ws,
        user_id=admin.user_id,
        action="model_rollback",
        target=target.model_version,
        details={"rolled_back_from": [p.model_version for p in current_live]},
    )
    await db.commit()

    forecast_run_id = _rescore_sync(target.model_version)
    return {
        "model_version": target.model_version,
        "stage": target.stage.value,
        "forecast_run_id": forecast_run_id,
    }
