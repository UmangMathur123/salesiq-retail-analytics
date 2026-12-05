"""Price what-if estimator with observed-range guardrails and low-variance warnings (FR-16, FR-17)."""

from typing import Any

import numpy as np


def run_price_whatif(
    *,
    item_id: str,
    store_id: str,
    planned_price: float,
    base_forecast_units: list[float],
    historical_prices: list[float],
    historical_units: list[float],
) -> dict[str, Any]:
    """Compare planned price scenario vs base case within observed historical price range."""
    prices = np.asarray([p for p in historical_prices if p is not None and p > 0], dtype=float)
    units = np.asarray(historical_units[: len(prices)], dtype=float)
    if len(prices) == 0:
        raise ValueError(f"No historical price records found for {store_id}:{item_id}.")

    min_p = float(np.min(prices))
    max_p = float(np.max(prices))
    base_price = float(prices[-1])

    if planned_price < min_p or planned_price > max_p:
        raise ValueError(
            f"Planned price {planned_price:.2f} is outside observed historical range [{min_p:.2f}, {max_p:.2f}]."
        )

    price_cv = float(np.std(prices) / np.mean(prices)) if np.mean(prices) > 0 else 0.0
    low_variance_warning = price_cv < 0.03
    warnings: list[str] = []
    if low_variance_warning:
        warnings.append("Historical price variation is very low (CV < 3%); elasticity estimate has high uncertainty.")

    # Estimate log-log elasticity from historical positive observations; constrain to realistic retail bounds
    elasticity = -0.8
    if len(prices) >= 14 and np.std(prices) > 1e-4:
        mask = (prices > 0) & (units > 0)
        if np.sum(mask) >= 10:
            log_p = np.log(prices[mask])
            log_u = np.log(units[mask])
            var_p = float(np.var(log_p))
            if var_p > 1e-6:
                slope = float(np.cov(log_p, log_u, ddof=0)[0, 1] / var_p)
                elasticity = float(np.clip(slope, -3.0, 0.2))

    base_units = np.asarray(base_forecast_units, dtype=float)
    ratio = planned_price / base_price if base_price > 0 else 1.0
    demand_multiplier = float(ratio**elasticity)
    scenario_units = np.maximum(0.0, base_units * demand_multiplier)

    base_total_units = float(np.sum(base_units))
    scen_total_units = float(np.sum(scenario_units))
    base_total_revenue = round(base_total_units * base_price, 2)
    scen_total_revenue = round(scen_total_units * planned_price, 2)

    return {
        "store_id": store_id,
        "item_id": item_id,
        "label": "Model estimate (non-causal price what-if)",
        "is_model_estimate": True,
        "base_price": round(base_price, 2),
        "planned_price": round(planned_price, 2),
        "observed_price_range": {"min": round(min_p, 2), "max": round(max_p, 2)},
        "estimated_elasticity": round(elasticity, 3),
        "low_variance_warning": low_variance_warning,
        "warnings": warnings,
        "base_28d_units": round(base_total_units, 2),
        "scenario_28d_units": round(scen_total_units, 2),
        "base_28d_revenue": base_total_revenue,
        "scenario_28d_revenue": scen_total_revenue,
        "revenue_delta": round(scen_total_revenue - base_total_revenue, 2),
        "daily_comparison": [
            {
                "day_index": i + 1,
                "base_units": round(float(b), 2),
                "scenario_units": round(float(s), 2),
                "base_revenue": round(float(b) * base_price, 2),
                "scenario_revenue": round(float(s) * planned_price, 2),
            }
            for i, (b, s) in enumerate(zip(base_units, scenario_units, strict=True))
        ],
    }
