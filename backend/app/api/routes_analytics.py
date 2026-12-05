"""Catalog, sales summary, forecast, SHAP explanation, and CSV export routes (FR-09..15, FR-22)."""

import csv
import datetime as dt
import io

from app.api.deps import get_current_user
from app.api.errors import APIError
from app.db.models import (
    Calendar,
    DailySale,
    Dataset,
    Forecast,
    Item,
    Recommendation,
    Store,
    User,
    WeeklyPrice,
)
from app.db.session import get_db
from app.services.cache import cache_service
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import asc, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["analytics-and-forecasts"])


@router.get("/catalog")
async def get_catalog(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return active stores, categories, departments, and items in user's workspace."""
    ws = user.workspace_id
    stores = (await db.execute(select(Store).where(Store.workspace_id == ws).order_by(Store.store_id))).scalars().all()
    items = (await db.execute(select(Item).where(Item.workspace_id == ws).order_by(Item.item_id))).scalars().all()
    categories = sorted({i.cat_id for i in items})
    departments = sorted({i.dept_id for i in items})
    return {
        "stores": [{"store_id": s.store_id, "state_id": s.state_id} for s in stores],
        "categories": categories,
        "departments": departments,
        "items": [
            {
                "item_id": i.item_id,
                "dept_id": i.dept_id,
                "cat_id": i.cat_id,
                "demand_class": i.demand_class,
            }
            for i in items
        ],
    }


@router.get("/sales/summary")
async def get_sales_summary(
    store_id: str | None = Query(default=None),
    cat_id: str | None = Query(default=None),
    item_id: str | None = Query(default=None),
    start_date: dt.date | None = Query(default=None),
    end_date: dt.date | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return sales KPIs, daily trend, weekday seasonality, and top/bottom products (FR-09)."""
    ws = user.workspace_id
    stmt = (
        select(
            DailySale.date,
            DailySale.store_id,
            DailySale.item_id,
            DailySale.units,
            DailySale.revenue,
            Item.dept_id,
            Item.cat_id,
            Calendar.weekday,
            Calendar.wday,
            WeeklyPrice.sell_price,
            WeeklyPrice.pre_launch,
        )
        .join(Item, (DailySale.item_id == Item.item_id) & (DailySale.workspace_id == Item.workspace_id))
        .join(Calendar, (DailySale.date == Calendar.date) & (DailySale.workspace_id == Calendar.workspace_id))
        .outerjoin(
            WeeklyPrice,
            (WeeklyPrice.workspace_id == DailySale.workspace_id)
            & (WeeklyPrice.store_id == DailySale.store_id)
            & (WeeklyPrice.item_id == DailySale.item_id)
            & (WeeklyPrice.wm_yr_wk == Calendar.wm_yr_wk),
        )
        .where(DailySale.workspace_id == ws)
    )
    if store_id:
        stmt = stmt.where(DailySale.store_id == store_id)
    if cat_id:
        stmt = stmt.where(Item.cat_id == cat_id)
    if item_id:
        stmt = stmt.where(DailySale.item_id == item_id)
    if start_date:
        stmt = stmt.where(DailySale.date >= start_date)
    if end_date:
        stmt = stmt.where(DailySale.date <= end_date)

    rows = (await db.execute(stmt)).all()
    if not rows:
        return {
            "kpis": {"total_units": 0.0, "estimated_revenue": 0.0, "avg_daily_units": 0.0, "days": 0},
            "trend": [],
            "seasonality": [],
            "top_products": [],
            "bottom_products": [],
        }

    daily_map: dict[dt.date, dict[str, float]] = {}
    weekday_map: dict[str, dict[str, float]] = {}
    product_map: dict[str, dict[str, float]] = {}
    total_units = 0.0
    total_revenue = 0.0

    for r in rows:
        u = float(r.units)
        if r.revenue is not None and (float(r.revenue) > 0 or r.sell_price is None):
            rev = float(r.revenue)
        elif r.sell_price is not None and not r.pre_launch:
            rev = u * float(r.sell_price)
        else:
            rev = 0.0
        total_units += u
        total_revenue += rev

        d_bucket = daily_map.setdefault(r.date, {"units": 0.0, "revenue": 0.0})
        d_bucket["units"] += u
        d_bucket["revenue"] += rev

        w_bucket = weekday_map.setdefault(r.weekday, {"units": 0.0, "count": 0.0, "wday": float(r.wday)})
        w_bucket["units"] += u
        w_bucket["count"] += 1.0

        p_bucket = product_map.setdefault(r.item_id, {"units": 0.0, "revenue": 0.0})
        p_bucket["units"] += u
        p_bucket["revenue"] += rev

    trend = [
        {"date": d.isoformat(), "units": round(v["units"], 2), "estimated_revenue": round(v["revenue"], 2)}
        for d, v in sorted(daily_map.items())
    ]
    seasonality = [
        {
            "weekday": wk,
            "wday": int(v["wday"]),
            "avg_units": round(v["units"] / max(1.0, v["count"]), 2),
        }
        for wk, v in sorted(weekday_map.items(), key=lambda kv: kv[1]["wday"])
    ]
    sorted_products = sorted(product_map.items(), key=lambda kv: kv[1]["units"], reverse=True)
    top_products = [
        {"item_id": k, "units": round(v["units"], 2), "estimated_revenue": round(v["revenue"], 2)}
        for k, v in sorted_products[:5]
    ]
    bottom_products = [
        {"item_id": k, "units": round(v["units"], 2), "estimated_revenue": round(v["revenue"], 2)}
        for k, v in sorted_products[-5:][::-1]
    ]

    active_ds = (
        await db.execute(
            select(Dataset.data_fresh_as_of).where(Dataset.workspace_id == ws, Dataset.is_active.is_(True)).limit(1)
        )
    ).scalar_one_or_none()

    return {
        "data_fresh_as_of": active_ds.isoformat() if active_ds else None,
        "forecast_update_mode": "Batch-updated after each sync (not per-second real-time)",
        "kpis": {
            "total_units": round(total_units, 2),
            "estimated_revenue": round(total_revenue, 2),
            "avg_daily_units": round(total_units / max(1, len(daily_map)), 2),
            "days": len(daily_map),
        },
        "trend": trend[-90:],
        "seasonality": seasonality,
        "top_products": top_products,
        "bottom_products": bottom_products,
    }


@router.get("/forecasts")
async def get_forecasts(
    level: str = Query(default="item"),
    node_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return live forecasts and 80% intervals for the user's workspace, cached by forecast_run_id."""
    ws = user.workspace_id
    live_run_row = (
        await db.execute(
            select(Forecast.forecast_run_id, Forecast.forecast_origin, Forecast.model_version, Forecast.data_version)
            .where(Forecast.workspace_id == ws, Forecast.is_live.is_(True))
            .limit(1)
        )
    ).first()
    if not live_run_row:
        return {"forecast_run_id": None, "items": [], "total": 0, "limit": limit, "offset": offset}

    run_id, origin_date, model_ver, data_ver = live_run_row
    cache_key = cache_service.build_key("forecasts", run_id, ws, level, node_id or "all", limit, offset)
    cached = await cache_service.get_json(cache_key)
    if cached is not None:
        return cached

    base_stmt = select(Forecast).where(
        Forecast.workspace_id == ws, Forecast.forecast_run_id == run_id, Forecast.level == level
    )
    count_stmt = select(func.count(Forecast.id)).where(
        Forecast.workspace_id == ws, Forecast.forecast_run_id == run_id, Forecast.level == level
    )
    if node_id:
        base_stmt = base_stmt.where(Forecast.node_id == node_id)
        count_stmt = count_stmt.where(Forecast.node_id == node_id)

    total = (await db.execute(count_stmt)).scalar_one() or 0
    rows = (
        (
            await db.execute(
                base_stmt.order_by(asc(Forecast.node_id), asc(Forecast.target_date)).offset(offset).limit(limit)
            )
        )
        .scalars()
        .all()
    )

    active_ds = (
        await db.execute(
            select(Dataset.data_fresh_as_of).where(Dataset.workspace_id == ws, Dataset.is_active.is_(True)).limit(1)
        )
    ).scalar_one_or_none()

    payload = {
        "forecast_run_id": run_id,
        "forecast_origin": origin_date.isoformat(),
        "data_fresh_as_of": active_ds.isoformat() if active_ds else origin_date.isoformat(),
        "forecast_update_mode": "Batch-updated after each sync",
        "model_version": model_ver,
        "data_version": data_ver,
        "level": level,
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "node_id": r.node_id,
                "target_date": r.target_date.isoformat(),
                "point": r.point,
                "raw_point": r.raw_point,
                "q10": r.q10,
                "q50": r.q50,
                "q90": r.q90,
            }
            for r in rows
        ],
    }
    await cache_service.set_json(cache_key, payload)
    return payload


@router.get("/forecasts/explanations")
async def get_forecast_explanations(
    node_id: str = Query(...),
    target_date: dt.date | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return plain-language SHAP feature attributions computed before reconciliation (FR-15)."""
    stmt = (
        select(Forecast)
        .where(
            Forecast.workspace_id == user.workspace_id,
            Forecast.is_live.is_(True),
            Forecast.level == "item",
            Forecast.node_id == node_id,
        )
        .order_by(asc(Forecast.target_date))
    )
    if target_date:
        stmt = stmt.where(Forecast.target_date == target_date)

    row = (await db.execute(stmt.limit(1))).scalar_one_or_none()
    if not row:
        raise APIError(status.HTTP_404_NOT_FOUND, "forecast_not_found", "No live forecast found for node.")

    return {
        "node_id": row.node_id,
        "target_date": row.target_date.isoformat(),
        "forecast_origin": row.forecast_origin.isoformat(),
        "model_version": row.model_version,
        "label": "Model explanations (pre-reconciliation SHAP attributions)",
        "raw_point": row.raw_point,
        "reconciled_point": row.point,
        "drivers": row.explanations_json or [],
    }


@router.get("/exports/{export_type}")
async def export_csv(
    export_type: str,
    node_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Download live forecasts or reorder recommendations as CSV (FR-22)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    ws = user.workspace_id

    if export_type == "forecasts":
        stmt = (
            select(Forecast)
            .where(Forecast.workspace_id == ws, Forecast.is_live.is_(True))
            .order_by(Forecast.level, Forecast.node_id, Forecast.target_date)
        )
        if node_id:
            stmt = stmt.where(Forecast.node_id == node_id)
        rows = (await db.execute(stmt)).scalars().all()
        writer.writerow(
            [
                "forecast_run_id",
                "level",
                "node_id",
                "forecast_origin",
                "target_date",
                "point",
                "q10",
                "q50",
                "q90",
                "model_version",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r.forecast_run_id,
                    r.level,
                    r.node_id,
                    r.forecast_origin,
                    r.target_date,
                    r.point,
                    r.q10,
                    r.q50,
                    r.q90,
                    r.model_version,
                ]
            )
    elif export_type == "recommendations":
        rows = (
            (
                await db.execute(
                    select(Recommendation)
                    .where(Recommendation.workspace_id == ws)
                    .order_by(desc(Recommendation.order_qty))
                )
            )
            .scalars()
            .all()
        )
        writer.writerow(
            [
                "recommendation_id",
                "store_id",
                "item_id",
                "safety_stock",
                "rop",
                "order_qty",
                "risk_level",
                "is_simulated",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r.recommendation_id,
                    r.store_id,
                    r.item_id,
                    r.safety_stock,
                    r.rop,
                    r.order_qty,
                    r.risk_level,
                    r.is_simulated,
                ]
            )
    else:
        raise APIError(
            status.HTTP_400_BAD_REQUEST, "invalid_export_type", "Supported exports: forecasts, recommendations."
        )

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="ssip_{export_type}.csv"'},
    )
