"""Inventory optimization, cumulative lead-time uncertainty, and policy simulation (FR-18..20, MLR-07..08)."""

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.stats import norm


@dataclass
class InventoryAdvice:
    store_id: str
    item_id: str
    on_hand: float
    on_order: float
    lead_time_days: int
    service_level: float
    expected_lead_time_demand: float
    safety_stock: float
    rop: float
    order_qty: float
    risk_level: str
    is_simulated: bool = True


def compute_inventory_advice(
    *,
    store_id: str,
    item_id: str,
    daily_points: list[float],
    daily_q10: list[float],
    daily_q90: list[float],
    on_hand: float,
    on_order: float,
    lead_time_days: int,
    service_level: float,
    review_period_days: int = 7,
) -> InventoryAdvice:
    """Compute safety stock, ROP, and order qty using cumulative lead-time uncertainty (MLR-07).

    Instead of summing daily quantiles, daily interval half-widths are converted to per-day
    standard deviations (q90 - q10) / (2 * 1.2815) and combined over lead time L assuming
    moderate day-to-day error correlation (rho = 0.2) to estimate cumulative lead-time sigma.
    """
    pts = np.asarray(daily_points, dtype=float)
    q10s = np.asarray(daily_q10, dtype=float)
    q90s = np.asarray(daily_q90, dtype=float)
    if len(pts) == 0:
        pts = np.array([0.0])
        q10s = np.array([0.0])
        q90s = np.array([0.0])

    L = max(1, min(int(lead_time_days), len(pts)))
    lt_demand = float(np.sum(pts[:L]))

    # Estimate daily forecast error std from calibrated 80% interval (z_0.9 = 1.28155)
    daily_sigmas = np.maximum(0.1, (q90s[:L] - q10s[:L]) / (2.0 * 1.28155))
    rho = 0.20
    var_sum = float(np.sum(daily_sigmas**2))
    cov_sum = rho * float((np.sum(daily_sigmas) ** 2) - np.sum(daily_sigmas**2))
    sigma_lt = float(np.sqrt(max(0.0, var_sum + cov_sum)))

    clamped_sl = min(0.995, max(0.50, float(service_level)))
    z_val = float(norm.ppf(clamped_sl))
    safety_stock = max(0.0, z_val * sigma_lt)
    rop = lt_demand + safety_stock

    # Cycle target covers lead time + review period
    cycle_horizon = min(len(pts), L + max(1, review_period_days))
    target_stock = float(np.sum(pts[:cycle_horizon])) + safety_stock
    inventory_position = float(on_hand) + float(on_order)

    order_qty = max(0.0, target_stock - inventory_position) if inventory_position <= rop else 0.0

    if on_hand <= lt_demand * 0.6:
        risk_level = "high"
    elif inventory_position <= rop:
        risk_level = "medium"
    else:
        risk_level = "low"

    return InventoryAdvice(
        store_id=store_id,
        item_id=item_id,
        on_hand=round(float(on_hand), 2),
        on_order=round(float(on_order), 2),
        lead_time_days=int(lead_time_days),
        service_level=clamped_sl,
        expected_lead_time_demand=round(lt_demand, 2),
        safety_stock=round(safety_stock, 2),
        rop=round(rop, 2),
        order_qty=round(order_qty, 2),
        risk_level=risk_level,
        is_simulated=True,
    )


def _simulate_single_policy(
    actual_demand: np.ndarray,
    forecast_series: np.ndarray,
    daily_sigma: np.ndarray,
    *,
    starting_stock: float,
    lead_time_days: int,
    service_level: float,
    ordering_cost: float,
    holding_cost: float,
    stockout_cost: float,
) -> dict[str, float]:
    """Run deterministic daily inventory simulation on identical demand/cost inputs (MLR-08)."""
    z_val = float(norm.ppf(min(0.995, max(0.50, service_level))))
    L = max(1, int(lead_time_days))
    on_hand = float(starting_stock)
    pipeline: dict[int, float] = {}  # arrival_day_idx -> qty

    total_demand = 0.0
    total_fulfilled = 0.0
    stockout_days = 0
    ending_stocks: list[float] = []
    total_ordering_cost = 0.0
    total_holding_cost = 0.0
    total_stockout_cost = 0.0
    orders_placed = 0

    for day_idx, demand in enumerate(actual_demand):
        # Receive arriving orders at start of day
        if day_idx in pipeline:
            on_hand += pipeline.pop(day_idx)

        d_val = max(0.0, float(demand))
        total_demand += d_val
        sold = min(on_hand, d_val)
        unmet = d_val - sold
        on_hand -= sold
        total_fulfilled += sold

        if unmet > 1e-6:
            stockout_days += 1
            total_stockout_cost += unmet * stockout_cost

        ending_stocks.append(on_hand)
        total_holding_cost += on_hand * holding_cost

        # Compute ROP from forecast over next L days
        f_window = forecast_series[day_idx : day_idx + L]
        s_window = daily_sigma[day_idx : day_idx + L]
        if len(f_window) < L:
            pad = L - len(f_window)
            f_window = np.pad(f_window, (0, pad), mode="edge")
            s_window = np.pad(s_window, (0, pad), mode="edge")
        sigma_lt = float(np.sqrt(np.sum(s_window**2)))
        rop = float(np.sum(f_window)) + z_val * sigma_lt
        on_order = sum(pipeline.values())
        inv_pos = on_hand + on_order

        if inv_pos <= rop:
            # Order up to L + 7 days coverage
            cycle_demand = float(np.mean(f_window)) * (L + 7)
            qty = max(1.0, round(cycle_demand + z_val * sigma_lt - inv_pos, 2))
            arrival_day = day_idx + L
            pipeline[arrival_day] = pipeline.get(arrival_day, 0.0) + qty
            total_ordering_cost += ordering_cost
            orders_placed += 1

    fill_rate = (total_fulfilled / total_demand) if total_demand > 0 else 1.0
    total_cost = total_ordering_cost + total_holding_cost + total_stockout_cost
    return {
        "fill_rate": round(fill_rate, 4),
        "stockout_days": int(stockout_days),
        "avg_stock": round(float(np.mean(ending_stocks)) if ending_stocks else 0.0, 2),
        "orders_placed": int(orders_placed),
        "ordering_cost": round(total_ordering_cost, 2),
        "holding_cost": round(total_holding_cost, 2),
        "stockout_cost": round(total_stockout_cost, 2),
        "total_cost": round(total_cost, 2),
    }


def compare_inventory_policies(
    *,
    actual_demand: np.ndarray,
    model_forecast: np.ndarray,
    model_sigma: np.ndarray,
    starting_stock: float,
    lead_time_days: int,
    service_level: float,
    ordering_cost: float,
    holding_cost: float,
    stockout_cost: float,
) -> dict[str, Any]:
    """Compare forecast-driven policy vs 28-day moving-average baseline on same history/costs (FR-20, MLR-08)."""
    # Simple moving-average baseline forecast (trailing 28-day mean & std)
    ma_forecast = np.zeros_like(actual_demand, dtype=float)
    ma_sigma = np.zeros_like(actual_demand, dtype=float)
    for idx in range(len(actual_demand)):
        start = max(0, idx - 28)
        hist = actual_demand[start:idx] if idx > 0 else actual_demand[:1]
        ma_forecast[idx] = float(np.mean(hist))
        ma_sigma[idx] = max(0.5, float(np.std(hist)))

    # Evaluate on tail window where moving average has warm history
    eval_start = min(28, max(0, len(actual_demand) // 3))
    eval_actual = actual_demand[eval_start:]
    eval_model_f = model_forecast[eval_start:]
    eval_model_s = model_sigma[eval_start:]
    eval_ma_f = ma_forecast[eval_start:]
    eval_ma_s = ma_sigma[eval_start:]

    forecast_policy = _simulate_single_policy(
        eval_actual,
        eval_model_f,
        eval_model_s,
        starting_stock=starting_stock,
        lead_time_days=lead_time_days,
        service_level=service_level,
        ordering_cost=ordering_cost,
        holding_cost=holding_cost,
        stockout_cost=stockout_cost,
    )
    ma_policy = _simulate_single_policy(
        eval_actual,
        eval_ma_f,
        eval_ma_s,
        starting_stock=starting_stock,
        lead_time_days=lead_time_days,
        service_level=service_level,
        ordering_cost=ordering_cost,
        holding_cost=holding_cost,
        stockout_cost=stockout_cost,
    )
    cost_delta = round(forecast_policy["total_cost"] - ma_policy["total_cost"], 2)
    cost_savings_pct = round((-cost_delta / ma_policy["total_cost"]) * 100.0, 2) if ma_policy["total_cost"] > 0 else 0.0

    return {
        "is_simulated": True,
        "label": "Simulated inventory policy comparison (historical replay; not a live ERP order)",
        "simulation_days": int(len(eval_actual)),
        "parameters": {
            "starting_stock": starting_stock,
            "lead_time_days": lead_time_days,
            "service_level": service_level,
            "ordering_cost": ordering_cost,
            "holding_cost_per_unit_day": holding_cost,
            "stockout_cost_per_unit": stockout_cost,
        },
        "forecast_policy": forecast_policy,
        "moving_average_policy": ma_policy,
        "cost_delta": cost_delta,
        "cost_savings_pct": cost_savings_pct,
    }
