"""ML forecasting, reconciliation, conformal bounds, inventory policy, and price what-if tests."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from app.db.models import Forecast
from app.db.session import SyncSessionLocal
from app.ml.reconcile import apply_conformal_bounds, reconcile_hierarchy_nonnegative
from app.services.inventory import compare_inventory_policies, compute_inventory_advice
from app.services.whatif import run_price_whatif


def test_live_forecasts_non_negative_and_reconciled(test_env_dir: Path):
    with SyncSessionLocal() as db:
        rows = db.query(Forecast).filter(Forecast.is_live.is_(True)).all()
    assert len(rows) > 0
    for r in rows:
        assert r.point >= 0.0
        assert r.q10 >= 0.0
        assert r.q10 <= r.q50 <= r.q90

    df = pd.DataFrame(
        [
            {
                "level": r.level,
                "node_id": r.node_id,
                "target_date": r.target_date,
                "point": r.point,
                "q10": r.q10,
                "q90": r.q90,
            }
            for r in rows
        ]
    )
    items_sum = df[df["level"] == "item"].groupby("target_date")["point"].sum()
    store_sum = df[df["level"] == "store"].groupby("target_date")["point"].sum()
    max_gap = float((items_sum - store_sum).abs().max())
    assert max_gap <= 0.01

    # MLR-06: higher-level intervals must NOT equal naive sum of item quantiles
    item_q90_sum = df[df["level"] == "item"].groupby("target_date")["q90"].sum()
    store_q90 = df[df["level"] == "store"].groupby("target_date")["q90"].sum()
    assert (store_q90 < item_q90_sum).all()


def test_conformal_calibration_adjusts_bounds():
    pt = np.array([10.0, 10.0])
    q10 = np.array([8.0, 8.0])
    q50 = np.array([10.0, 10.0])
    q90 = np.array([12.0, 12.0])
    residuals = np.array([0.5, 1.0, 1.5, 2.0, 2.5])
    cq10, cq50, cq90 = apply_conformal_bounds(pt, q10, q50, q90, residuals, alpha=0.20)
    assert np.all(cq10 <= q10)
    assert np.all(cq90 >= q90)
    assert np.all(cq10 >= 0.0)


def test_reconcile_hierarchy_additivity():
    df = pd.DataFrame(
        [
            {
                "store_id": "CA_1",
                "item_id": "A",
                "dept_id": "F1",
                "cat_id": "FOODS",
                "state_id": "CA",
                "target_date": "2026-01-01",
                "point": 5.5,
                "q10": 3.0,
                "q50": 5.5,
                "q90": 8.0,
            },
            {
                "store_id": "CA_1",
                "item_id": "B",
                "dept_id": "F1",
                "cat_id": "FOODS",
                "state_id": "CA",
                "target_date": "2026-01-01",
                "point": 4.5,
                "q10": 2.0,
                "q50": 4.5,
                "q90": 7.0,
            },
        ]
    )
    rec, gap = reconcile_hierarchy_nonnegative(df)
    assert gap <= 0.01
    dept_pt = float(rec[rec["level"] == "department"]["point"].iloc[0])
    assert abs(dept_pt - 10.0) <= 0.01


def test_inventory_advice_and_policy_simulation():
    advice = compute_inventory_advice(
        store_id="CA_1",
        item_id="FOODS_1_001",
        daily_points=[10.0] * 28,
        daily_q10=[6.0] * 28,
        daily_q90=[14.0] * 28,
        on_hand=12.0,
        on_order=0.0,
        lead_time_days=3,
        service_level=0.95,
    )
    assert advice.is_simulated is True
    assert advice.safety_stock > 0.0
    assert advice.rop > 30.0
    assert advice.order_qty > 0.0
    assert advice.risk_level in ("high", "medium", "low")

    rng = np.random.default_rng(7)
    demand = rng.poisson(10.0, size=90).astype(float)
    sim = compare_inventory_policies(
        actual_demand=demand,
        model_forecast=np.full(90, 10.0),
        model_sigma=np.full(90, 3.0),
        starting_stock=30.0,
        lead_time_days=3,
        service_level=0.95,
        ordering_cost=25.0,
        holding_cost=0.05,
        stockout_cost=4.0,
    )
    assert sim["is_simulated"] is True
    assert 0.0 <= sim["forecast_policy"]["fill_rate"] <= 1.0
    assert "total_cost" in sim["moving_average_policy"]


def test_price_whatif_enforces_observed_range_and_low_variance_warning():
    with pytest.raises(ValueError, match="outside observed historical range"):
        run_price_whatif(
            item_id="FOODS_1_001",
            store_id="CA_1",
            planned_price=99.0,
            base_forecast_units=[10.0] * 28,
            historical_prices=[2.5, 2.6, 2.7],
            historical_units=[12.0, 11.0, 10.0],
        )

    res = run_price_whatif(
        item_id="FOODS_1_001",
        store_id="CA_1",
        planned_price=2.50,
        base_forecast_units=[10.0] * 28,
        historical_prices=[2.50] * 30,
        historical_units=[10.0] * 30,
    )
    assert res["is_model_estimate"] is True
    assert res["low_variance_warning"] is True
