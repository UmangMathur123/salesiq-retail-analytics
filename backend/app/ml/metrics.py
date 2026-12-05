"""Forecast accuracy, quantile, coverage, bias, and reduced-scope WRMSSE metrics (MLR-03, MLR-04)."""

from collections.abc import Iterable

import numpy as np
import pandas as pd


def mae(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Mean Absolute Error."""
    return float(np.mean(np.abs(np.asarray(y_true) - np.asarray(y_pred))))


def bias(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Mean forecast error (pred - actual); positive indicates over-forecasting."""
    return float(np.mean(np.asarray(y_pred) - np.asarray(y_true)))


def pinball_loss(y_true: np.ndarray, y_quant: np.ndarray, q: float) -> float:
    """Pinball (quantile) loss at probability level q in (0, 1)."""
    diff = np.asarray(y_true) - np.asarray(y_quant)
    return float(np.mean(np.maximum(q * diff, (q - 1.0) * diff)))


def interval_coverage(y_true: np.ndarray, lower: np.ndarray, upper: np.ndarray) -> float:
    """Empirical coverage fraction of [lower, upper]."""
    y = np.asarray(y_true)
    return float(np.mean((y >= np.asarray(lower)) & (y <= np.asarray(upper))))


def rmsse_series(train_units: np.ndarray, y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Root Mean Squared Scaled Error for one series using in-sample 1-step squared diffs."""
    train = np.asarray(train_units, dtype=float)
    # Trim leading zeros (inactive pre-launch period) per M5 convention
    nz_idx = np.flatnonzero(train > 0)
    if len(nz_idx) > 0:
        train = train[nz_idx[0] :]
    if len(train) < 2:
        denom = 1.0
    else:
        diffs = np.diff(train)
        denom = float(np.mean(diffs**2))
        if denom <= 1e-9:
            denom = 1.0
    mse = float(np.mean((np.asarray(y_true, dtype=float) - np.asarray(y_pred, dtype=float)) ** 2))
    return float(np.sqrt(mse / denom))


def compute_hierarchy_weights_and_wrmsse(
    train_panel: pd.DataFrame,
    eval_df: pd.DataFrame,
    levels: Iterable[str] = ("item", "dept", "category", "store"),
) -> tuple[float, dict[str, float]]:
    """Compute documented reduced-scope WRMSSE across active hierarchy levels (MLR-04).

    Each series in a level is weighted by its dollar sales over the last 28 training days.
    Not comparable to the full Kaggle 42,840-series leaderboard.
    """
    train = train_panel.copy()
    train["date"] = pd.to_datetime(train["date"])
    max_train_date = train["date"].max()
    recent_cutoff = max_train_date - pd.Timedelta(days=27)
    recent = train[train["date"] >= recent_cutoff].copy()
    recent["dollar_sales"] = recent["units"] * recent["sell_price"].fillna(0.0)

    level_col_map = {
        "item": ["store_id", "item_id"],
        "dept": ["store_id", "dept_id"],
        "category": ["store_id", "cat_id"],
        "store": ["store_id"],
        "state": ["state_id"],
    }

    level_scores: dict[str, float] = {}
    for lvl in levels:
        cols = level_col_map.get(lvl)
        if not cols or any(c not in eval_df.columns for c in cols):
            continue

        # Aggregate train history, recent dollar weights, and evaluation actuals/preds
        eval_date_col = "target_date" if "target_date" in eval_df.columns else "date"
        train_agg = train.groupby(cols + ["date"], as_index=False)["units"].sum()
        eval_agg = eval_df.groupby(cols + [eval_date_col], as_index=False)[["units", "point"]].sum()
        weights_agg = recent.groupby(cols, as_index=False)["dollar_sales"].sum()
        total_dollars = float(weights_agg["dollar_sales"].sum())

        keys = eval_agg[cols].drop_duplicates()
        weighted_sum = 0.0
        for key_row in keys.itertuples(index=False):
            mask_t = np.ones(len(train_agg), dtype=bool)
            mask_e = np.ones(len(eval_agg), dtype=bool)
            mask_w = np.ones(len(weights_agg), dtype=bool)
            for col, val in zip(cols, key_row, strict=True):
                mask_t &= train_agg[col] == val
                mask_e &= eval_agg[col] == val
                mask_w &= weights_agg[col] == val

            t_series = train_agg.loc[mask_t].sort_values("date")["units"].to_numpy()
            e_sub = eval_agg.loc[mask_e].sort_values(eval_date_col)
            score = rmsse_series(
                t_series,
                e_sub["units"].to_numpy(),
                e_sub["point"].to_numpy(),
            )
            if total_dollars > 0:
                w = float(weights_agg.loc[mask_w, "dollar_sales"].sum()) / total_dollars
            else:
                w = 1.0 / max(1, len(keys))
            weighted_sum += w * score

        level_scores[lvl] = weighted_sum

    if not level_scores:
        return 0.0, {}
    overall = float(np.mean(list(level_scores.values())))
    return overall, level_scores
