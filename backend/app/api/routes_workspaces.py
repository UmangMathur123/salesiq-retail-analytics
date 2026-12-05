"""Phase 5 Multi-workspace isolation, onboarding wizard, and sample M5 loader routes."""

import re
import uuid
from typing import Any

from app.api.deps import get_current_user, require_roles
from app.api.errors import APIError
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import (
    Dataset,
    Forecast,
    InventoryInput,
    Recommendation,
    User,
    UserRole,
    Workspace,
)
from app.db.session import SyncSessionLocal, get_db
from app.ml.pipeline import run_ml_pipeline
from app.pipeline.ingest import ingest_m5_dataset
from app.services.audit import record_audit
from app.services.inventory import compute_inventory_advice
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["workspaces-and-onboarding"])


class WorkspaceRegisterRequest(BaseModel):
    business_name: str = Field(min_length=2, max_length=128)
    admin_email: EmailStr
    admin_password: str = Field(min_length=8, max_length=128)


class OnboardingForecastRequest(BaseModel):
    horizon: int = Field(default=28, ge=7, le=90)


@router.get("/workspaces/current")
async def get_current_workspace(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return active workspace metadata and freshness summary."""
    ws = (await db.execute(select(Workspace).where(Workspace.workspace_id == user.workspace_id))).scalar_one_or_none()
    active_ds = (
        await db.execute(
            select(Dataset).where(Dataset.workspace_id == user.workspace_id, Dataset.is_active.is_(True)).limit(1)
        )
    ).scalar_one_or_none()
    ds_count = (
        await db.execute(select(func.count(Dataset.dataset_id)).where(Dataset.workspace_id == user.workspace_id))
    ).scalar_one() or 0
    return {
        "workspace_id": user.workspace_id,
        "name": ws.name if ws else user.workspace_id,
        "slug": ws.slug if ws else user.workspace_id,
        "dataset_versions": int(ds_count),
        "data_fresh_as_of": active_ds.data_fresh_as_of.isoformat() if active_ds else None,
        "active_verdict": active_ds.verdict if active_ds else None,
    }


@router.post("/workspaces/register", status_code=status.HTTP_201_CREATED)
async def register_business_workspace(
    payload: WorkspaceRegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create a new isolated business workspace with its initial Admin account."""
    existing = (await db.execute(select(User).where(User.email == payload.admin_email.lower()))).scalar_one_or_none()
    if existing:
        raise APIError(status.HTTP_409_CONFLICT, "email_exists", "Email already registered.")

    slug_base = re.sub(r"[^a-z0-9]+", "-", payload.business_name.lower()).strip("-") or "biz"
    ws_id = f"ws-{uuid.uuid4().hex[:10]}"
    ws = Workspace(
        workspace_id=ws_id,
        name=payload.business_name.strip(),
        slug=f"{slug_base[:40]}-{uuid.uuid4().hex[:6]}",
    )
    db.add(ws)
    await db.flush()

    admin_user = User(
        workspace_id=ws_id,
        email=payload.admin_email.lower(),
        password_hash=hash_password(payload.admin_password),
        role=UserRole.ADMIN,
        active=True,
    )
    db.add(admin_user)
    await db.flush()
    await record_audit(
        db,
        workspace_id=ws_id,
        user_id=admin_user.user_id,
        action="workspace_created",
        target=ws.name,
    )
    await db.commit()
    return {
        "workspace_id": ws_id,
        "name": ws.name,
        "slug": ws.slug,
        "admin_user_id": admin_user.user_id,
        "admin_email": admin_user.email,
    }


def _populate_workspace_inventory_recommendations(sdb, workspace_id: str) -> int:
    live_forecasts = (
        sdb.execute(
            select(Forecast)
            .where(
                Forecast.workspace_id == workspace_id,
                Forecast.is_live.is_(True),
                Forecast.level == "item",
            )
            .order_by(Forecast.node_id, Forecast.target_date)
        )
        .scalars()
        .all()
    )
    if not live_forecasts:
        return 0

    grouped: dict[str, list[Forecast]] = {}
    for f in live_forecasts:
        grouped.setdefault(f.node_id, []).append(f)

    sdb.query(Recommendation).filter(
        Recommendation.workspace_id == workspace_id, Recommendation.scenario_id == "default"
    ).delete()

    count = 0
    for node_id, rows in grouped.items():
        store_id, item_id = node_id.split(":", 1)
        inp = sdb.execute(
            select(InventoryInput).where(
                InventoryInput.workspace_id == workspace_id,
                InventoryInput.scenario_id == "default",
                InventoryInput.store_id == store_id,
                InventoryInput.item_id == item_id,
            )
        ).scalar_one_or_none()
        if not inp:
            inp = InventoryInput(
                workspace_id=workspace_id,
                scenario_id="default",
                store_id=store_id,
                item_id=item_id,
                on_hand=40.0,
                on_order=0.0,
                lead_time_days=3,
                service_level=0.95,
                is_simulated=True,
                stock_is_simulated=True,
                lead_time_is_simulated=True,
                cost_is_simulated=True,
            )
            sdb.add(inp)

        advice = compute_inventory_advice(
            store_id=store_id,
            item_id=item_id,
            daily_points=[r.point for r in rows],
            daily_q10=[r.q10 for r in rows],
            daily_q90=[r.q90 for r in rows],
            on_hand=inp.on_hand,
            on_order=inp.on_order,
            lead_time_days=inp.lead_time_days,
            service_level=inp.service_level,
        )
        sdb.add(
            Recommendation(
                workspace_id=workspace_id,
                scenario_id="default",
                forecast_run_id=rows[0].forecast_run_id,
                store_id=store_id,
                item_id=item_id,
                safety_stock=advice.safety_stock,
                rop=advice.rop,
                order_qty=advice.order_qty,
                risk_level=advice.risk_level,
                is_simulated=inp.is_simulated,
            )
        )
        count += 1
    sdb.commit()
    return count


@router.post("/workspaces/sample-m5")
async def load_sample_m5_into_workspace(
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Load the M5 sample dataset into the user's workspace so new users can explore immediately."""
    settings = get_settings()
    sales_file = settings.raw_path / "sales_train_evaluation.csv"
    if not sales_file.exists():
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
        from generate_sample_m5 import generate_m5_sample

        generate_m5_sample(settings.raw_path, num_days=240, seed=42)

    with SyncSessionLocal() as sdb:
        ing = ingest_m5_dataset(sdb, workspace_id=user.workspace_id)
        ml_summary = run_ml_pipeline(
            sdb,
            data_version=ing.data_version,
            retrain=True,
            auto_approve_if_first=True,
            workspace_id=user.workspace_id,
        )
        rec_count = _populate_workspace_inventory_recommendations(sdb, user.workspace_id)

    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="sample_dataset_loaded",
        target=ing.data_version,
    )
    await db.commit()
    return {
        "status": "loaded",
        "workspace_id": user.workspace_id,
        "series_count": ing.series_count,
        "daily_rows": ing.daily_rows,
        "recommendations_created": rec_count,
        "forecast_summary": ml_summary,
    }


@router.post("/onboarding/forecast")
async def run_onboarding_first_forecast(
    payload: OnboardingForecastRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Run first forecast and inventory recommendations for the workspace's active dataset."""
    ws = user.workspace_id
    active_ds = (
        await db.execute(select(Dataset).where(Dataset.workspace_id == ws, Dataset.is_active.is_(True)).limit(1))
    ).scalar_one_or_none()
    data_ver = f"ds-v{active_ds.version_num}-{active_ds.checksum[:8]}" if active_ds else "workspace-custom"

    with SyncSessionLocal() as sdb:
        try:
            ml_summary = run_ml_pipeline(
                sdb,
                data_version=data_ver,
                retrain=True,
                auto_approve_if_first=True,
                workspace_id=ws,
                horizon=payload.horizon,
            )
            rec_count = _populate_workspace_inventory_recommendations(sdb, ws)
        except ValueError as exc:
            raise APIError(status.HTTP_400_BAD_REQUEST, "onboarding_no_data", str(exc)) from exc

    await record_audit(
        db,
        workspace_id=ws,
        user_id=user.user_id,
        action="onboarding_forecast_completed",
        target=data_ver,
        details={"horizon": payload.horizon, "recommendations": rec_count},
    )
    await db.commit()
    return {
        "status": "ready",
        "workspace_id": ws,
        "horizon": payload.horizon,
        "recommendations_created": rec_count,
        "forecast_summary": ml_summary,
    }
