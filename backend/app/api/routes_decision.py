"""Decision support routes: price what-if, inventory inputs/advice/simulations, alerts, AI analyst."""

import datetime as dt

import numpy as np
from app.api.deps import get_current_user, require_roles
from app.api.errors import APIError
from app.api.schemas import (
    AlertPatchRequest,
    AssistantQueryRequest,
    InventoryInputRequest,
    InventorySimulationRequest,
    PriceScenarioRequest,
)
from app.db.models import (
    Alert,
    Calendar,
    DailySale,
    Forecast,
    InventoryInput,
    Recommendation,
    Scenario,
    User,
    UserRole,
    WeeklyPrice,
)
from app.db.session import get_db
from app.services.assistant import answer_analyst_query
from app.services.audit import record_audit
from app.services.inventory import compare_inventory_policies, compute_inventory_advice
from app.services.whatif import run_price_whatif
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import asc, delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["decision-support"])


async def _fetch_historical_price_rows(db: AsyncSession, ws: str, store_id: str, item_id: str):
    """Fetch observed positive historical price and unit pairs for a store-item series."""
    return (
        await db.execute(
            select(DailySale.units, WeeklyPrice.sell_price)
            .join(Calendar, (DailySale.date == Calendar.date) & (DailySale.workspace_id == Calendar.workspace_id))
            .join(
                WeeklyPrice,
                (WeeklyPrice.workspace_id == DailySale.workspace_id)
                & (WeeklyPrice.store_id == DailySale.store_id)
                & (WeeklyPrice.item_id == DailySale.item_id)
                & (WeeklyPrice.wm_yr_wk == Calendar.wm_yr_wk),
            )
            .where(
                DailySale.workspace_id == ws,
                DailySale.store_id == store_id,
                DailySale.item_id == item_id,
                WeeklyPrice.pre_launch.is_(False),
                WeeklyPrice.sell_price.is_not(None),
            )
            .order_by(asc(DailySale.date))
        )
    ).all()


@router.get("/scenarios/price/defaults")
async def get_price_scenario_defaults(
    store_id: str = Query(...),
    item_id: str = Query(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return observed base price and historical price range for a store-item pair."""
    hist_rows = await _fetch_historical_price_rows(db, user.workspace_id, store_id, item_id)
    prices = [float(r.sell_price) for r in hist_rows if r.sell_price is not None and float(r.sell_price) > 0]
    if not prices:
        return {"store_id": store_id, "item_id": item_id, "base_price": None, "observed_price_range": None}
    return {
        "store_id": store_id,
        "item_id": item_id,
        "base_price": round(prices[-1], 2),
        "observed_price_range": {"min": round(min(prices), 2), "max": round(max(prices), 2)},
    }


@router.post("/scenarios/price")
async def create_price_scenario(
    payload: PriceScenarioRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Run a non-causal price what-if scenario against base forecast (FR-16, FR-17)."""
    ws = user.workspace_id
    node_id = f"{payload.store_id}:{payload.item_id}"
    f_rows = (
        (
            await db.execute(
                select(Forecast)
                .where(
                    Forecast.workspace_id == ws,
                    Forecast.is_live.is_(True),
                    Forecast.level == "item",
                    Forecast.node_id == node_id,
                )
                .order_by(asc(Forecast.target_date))
            )
        )
        .scalars()
        .all()
    )
    if not f_rows:
        raise APIError(status.HTTP_404_NOT_FOUND, "forecast_not_found", f"No live forecast for {node_id}.")

    hist_rows = await _fetch_historical_price_rows(db, ws, payload.store_id, payload.item_id)

    try:
        result = run_price_whatif(
            item_id=payload.item_id,
            store_id=payload.store_id,
            planned_price=payload.planned_price,
            base_forecast_units=[r.point for r in f_rows],
            historical_prices=[float(r.sell_price) for r in hist_rows],
            historical_units=[float(r.units) for r in hist_rows],
        )
    except ValueError as exc:
        raise APIError(status.HTTP_400_BAD_REQUEST, "invalid_price_scenario", str(exc)) from exc

    scen = Scenario(
        workspace_id=ws,
        user_id=user.user_id,
        type="price_whatif",
        parameters_json=payload.model_dump(),
        result_json=result,
    )
    db.add(scen)
    await db.commit()
    return {"scenario_id": scen.scenario_id, **result}


@router.put("/inventory/inputs")
async def upsert_inventory_inputs(
    payload: InventoryInputRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Save inventory inputs/settings with simulated flag and refresh recommendation (FR-18, FR-19)."""
    ws = user.workspace_id
    existing = (
        await db.execute(
            select(InventoryInput).where(
                InventoryInput.workspace_id == ws,
                InventoryInput.scenario_id == payload.scenario_id,
                InventoryInput.store_id == payload.store_id,
                InventoryInput.item_id == payload.item_id,
            )
        )
    ).scalar_one_or_none()

    if existing:
        existing.on_hand = payload.on_hand
        existing.on_order = payload.on_order
        existing.lead_time_days = payload.lead_time_days
        existing.service_level = payload.service_level
        existing.ordering_cost = payload.ordering_cost
        existing.holding_cost_per_unit_day = payload.holding_cost_per_unit_day
        existing.stockout_cost_per_unit = payload.stockout_cost_per_unit
        existing.is_simulated = True
        existing.updated_at = dt.datetime.now(dt.UTC)
    else:
        existing = InventoryInput(
            workspace_id=ws,
            scenario_id=payload.scenario_id,
            store_id=payload.store_id,
            item_id=payload.item_id,
            on_hand=payload.on_hand,
            on_order=payload.on_order,
            lead_time_days=payload.lead_time_days,
            service_level=payload.service_level,
            ordering_cost=payload.ordering_cost,
            holding_cost_per_unit_day=payload.holding_cost_per_unit_day,
            stockout_cost_per_unit=payload.stockout_cost_per_unit,
            is_simulated=True,
        )
        db.add(existing)

    # Recompute recommendation for this SKU using live forecasts
    node_id = f"{payload.store_id}:{payload.item_id}"
    f_rows = (
        (
            await db.execute(
                select(Forecast)
                .where(
                    Forecast.workspace_id == ws,
                    Forecast.is_live.is_(True),
                    Forecast.level == "item",
                    Forecast.node_id == node_id,
                )
                .order_by(asc(Forecast.target_date))
            )
        )
        .scalars()
        .all()
    )
    if not f_rows:
        await db.commit()
        return {"status": "saved", "is_simulated": True, "recommendation": None}

    advice = compute_inventory_advice(
        store_id=payload.store_id,
        item_id=payload.item_id,
        daily_points=[r.point for r in f_rows],
        daily_q10=[r.q10 for r in f_rows],
        daily_q90=[r.q90 for r in f_rows],
        on_hand=payload.on_hand,
        on_order=payload.on_order,
        lead_time_days=payload.lead_time_days,
        service_level=payload.service_level,
    )

    await db.execute(
        delete(Recommendation).where(
            Recommendation.workspace_id == ws,
            Recommendation.scenario_id == payload.scenario_id,
            Recommendation.store_id == payload.store_id,
            Recommendation.item_id == payload.item_id,
        )
    )
    rec = Recommendation(
        workspace_id=ws,
        scenario_id=payload.scenario_id,
        forecast_run_id=f_rows[0].forecast_run_id,
        store_id=payload.store_id,
        item_id=payload.item_id,
        safety_stock=advice.safety_stock,
        rop=advice.rop,
        order_qty=advice.order_qty,
        risk_level=advice.risk_level,
        is_simulated=True,
    )
    db.add(rec)
    await record_audit(
        db,
        workspace_id=ws,
        user_id=user.user_id,
        action="inventory_inputs_updated",
        target=node_id,
        details={"lead_time_days": payload.lead_time_days, "service_level": payload.service_level},
    )
    await db.commit()
    return {"status": "saved", "is_simulated": True, "recommendation": advice.__dict__}


@router.get("/inventory/recommendations")
async def get_inventory_recommendations(
    scenario_id: str = Query(default="default"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List current reorder recommendations alongside real vs simulated inventory inputs (FR-18)."""
    ws = user.workspace_id
    inputs = (
        (
            await db.execute(
                select(InventoryInput).where(
                    InventoryInput.workspace_id == ws, InventoryInput.scenario_id == scenario_id
                )
            )
        )
        .scalars()
        .all()
    )
    input_map = {(i.store_id, i.item_id): i for i in inputs}

    recs = (
        (
            await db.execute(
                select(Recommendation)
                .where(Recommendation.workspace_id == ws, Recommendation.scenario_id == scenario_id)
                .order_by(desc(Recommendation.order_qty))
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )

    items_out = []
    any_simulated = False
    for r in recs:
        inp = input_map.get((r.store_id, r.item_id))
        stock_sim = inp.stock_is_simulated if inp else True
        lt_sim = inp.lead_time_is_simulated if inp else True
        cost_sim = inp.cost_is_simulated if inp else True
        row_sim = stock_sim or lt_sim or cost_sim
        any_simulated = any_simulated or row_sim
        items_out.append(
            {
                "recommendation_id": r.recommendation_id,
                "store_id": r.store_id,
                "item_id": r.item_id,
                "on_hand": inp.on_hand if inp else 40.0,
                "on_order": inp.on_order if inp else 0.0,
                "lead_time_days": inp.lead_time_days if inp else 3,
                "service_level": inp.service_level if inp else 0.95,
                "safety_stock": r.safety_stock,
                "rop": r.rop,
                "order_qty": r.order_qty,
                "risk_level": r.risk_level,
                "is_simulated": row_sim,
                "stock_is_simulated": stock_sim,
                "lead_time_is_simulated": lt_sim,
                "cost_is_simulated": cost_sim,
                "simulated_label": "Simulated inventory inputs & reorder advice"
                if row_sim
                else "Connected real inventory inputs",
            }
        )
    return {"is_simulated": any_simulated if items_out else True, "items": items_out}


@router.post("/inventory/simulations")
async def run_inventory_simulation(
    payload: InventorySimulationRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Simulate forecast-driven vs moving-average inventory policy on past demand (FR-20, MLR-08)."""
    ws = user.workspace_id
    hist = (
        await db.execute(
            select(DailySale.date, DailySale.units)
            .where(
                DailySale.workspace_id == ws,
                DailySale.store_id == payload.store_id,
                DailySale.item_id == payload.item_id,
            )
            .order_by(asc(DailySale.date))
        )
    ).all()
    if len(hist) < 35:
        raise APIError(
            status.HTTP_400_BAD_REQUEST,
            "insufficient_history",
            "At least 35 days of history required for policy simulation.",
        )

    actual = np.asarray([float(r.units) for r in hist[-120:]], dtype=float)
    # Use 7-day lag-aligned seasonal smoother as backtested forecast proxy when historical forecast archive is absent
    model_f = np.zeros_like(actual)
    model_s = np.zeros_like(actual)
    for idx in range(len(actual)):
        if idx >= 7:
            recent = actual[max(0, idx - 28) : idx]
            same_wday = actual[idx % 7 : idx : 7]
            model_f[idx] = 0.6 * float(np.mean(same_wday)) + 0.4 * float(np.mean(recent))
            model_s[idx] = max(0.5, float(np.std(recent)) * 0.85)
        else:
            model_f[idx] = float(np.mean(actual[: max(1, idx + 1)]))
            model_s[idx] = max(0.5, float(np.std(actual[:28])))

    sim_result = compare_inventory_policies(
        actual_demand=actual,
        model_forecast=model_f,
        model_sigma=model_s,
        starting_stock=payload.starting_stock,
        lead_time_days=payload.lead_time_days,
        service_level=payload.service_level,
        ordering_cost=payload.ordering_cost,
        holding_cost=payload.holding_cost_per_unit_day,
        stockout_cost=payload.stockout_cost_per_unit,
    )
    scen = Scenario(
        workspace_id=ws,
        user_id=user.user_id,
        type="inventory_simulation",
        parameters_json=payload.model_dump(),
        result_json=sim_result,
    )
    db.add(scen)
    await db.commit()
    return {"scenario_id": scen.scenario_id, **sim_result}


@router.get("/alerts")
async def list_alerts(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List demand anomaly, drift, and sync alerts for user's workspace (FR-21, FR-25)."""
    stmt = select(Alert).where(Alert.workspace_id == user.workspace_id).order_by(desc(Alert.created_at))
    if status_filter:
        stmt = stmt.where(Alert.status == status_filter)
    rows = (await db.execute(stmt.offset(offset).limit(limit))).scalars().all()
    return {
        "items": [
            {
                "alert_id": a.alert_id,
                "type": a.type,
                "severity": a.severity,
                "entity": a.entity,
                "message": a.message,
                "details": a.details_json,
                "status": a.status.value,
                "reviewed_by": a.reviewed_by,
                "created_at": a.created_at.isoformat(),
                "reviewed_at": a.reviewed_at.isoformat() if a.reviewed_at else None,
            }
            for a in rows
        ]
    }


@router.patch("/alerts/{alert_id}")
async def update_alert_status(
    alert_id: str,
    payload: AlertPatchRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark an alert as reviewed or dismissed (FR-21)."""
    alert = (
        await db.execute(select(Alert).where(Alert.alert_id == alert_id, Alert.workspace_id == user.workspace_id))
    ).scalar_one_or_none()
    if not alert:
        raise APIError(status.HTTP_404_NOT_FOUND, "alert_not_found", "Alert not found.")
    alert.status = payload.status
    alert.reviewed_by = user.user_id
    alert.reviewed_at = dt.datetime.now(dt.UTC)
    await db.commit()
    return {"alert_id": alert.alert_id, "status": alert.status.value, "reviewed_by": user.user_id}


@router.post("/assistant/query")
async def query_assistant(
    payload: AssistantQueryRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Ask the read-only AI analyst a question and receive grounded evidence (FR-26, FR-27)."""
    return await answer_analyst_query(db, user=user, question=payload.question)
