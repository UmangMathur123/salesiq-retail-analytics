"""Strictly causal feature engineering with zero future leakage (FR-07, MLR-02)."""

import numpy as np
import pandas as pd

FEATURE_COLUMNS = [
    "lag_1",
    "lag_7",
    "lag_14",
    "lag_28",
    "rolling_mean_7",
    "rolling_mean_28",
    "rolling_std_7",
    "rolling_std_28",
    "wday",
    "month",
    "is_weekend",
    "snap_active",
    "has_event",
    "sell_price",
    "price_rel_mean_28",
    "price_change_pct",
    "pre_launch",
    "store_idx",
    "dept_idx",
    "item_idx",
]

FEATURE_LABELS = {
    "lag_1": "Yesterday's unit sales",
    "lag_7": "Sales 7 days ago",
    "lag_14": "Sales 14 days ago",
    "lag_28": "Sales 28 days ago",
    "rolling_mean_7": "7-day average demand",
    "rolling_mean_28": "28-day average demand",
    "rolling_std_7": "7-day demand volatility",
    "rolling_std_28": "28-day demand volatility",
    "wday": "Day of week",
    "month": "Calendar month",
    "is_weekend": "Weekend effect",
    "snap_active": "SNAP benefit day",
    "has_event": "Calendar event / holiday",
    "sell_price": "Planned selling price",
    "price_rel_mean_28": "Price vs 28-day average",
    "price_change_pct": "Week-over-week price change",
    "pre_launch": "Pre-launch flag",
    "store_idx": "Store baseline effect",
    "dept_idx": "Department baseline effect",
    "item_idx": "Product baseline effect",
}


def build_features(panel_df: pd.DataFrame) -> pd.DataFrame:
    """Build lag, rolling, calendar, and price features using strictly past observations.

    Expected input columns:
      store_id, item_id, dept_id, cat_id, date, wm_yr_wk, wday, month,
      weekday, snap_ca, snap_tx, snap_wi, event_name_1, units, sell_price, pre_launch
    """
    df = panel_df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["store_id", "item_id", "date"]).reset_index(drop=True)

    grp = df.groupby(["store_id", "item_id"], sort=False)

    # Strictly causal demand lags (t-1, t-7, t-14, t-28)
    for lag in (1, 7, 14, 28):
        df[f"lag_{lag}"] = grp["units"].shift(lag)

    # Shifted by 1 day before rolling so target day t is never included in its own features
    shifted_units = grp["units"].shift(1)
    df["rolling_mean_7"] = shifted_units.groupby([df["store_id"], df["item_id"]]).transform(
        lambda s: s.rolling(7, min_periods=1).mean()
    )
    df["rolling_mean_28"] = shifted_units.groupby([df["store_id"], df["item_id"]]).transform(
        lambda s: s.rolling(28, min_periods=1).mean()
    )
    df["rolling_std_7"] = (
        shifted_units.groupby([df["store_id"], df["item_id"]])
        .transform(lambda s: s.rolling(7, min_periods=2).std())
        .fillna(0.0)
    )
    df["rolling_std_28"] = (
        shifted_units.groupby([df["store_id"], df["item_id"]])
        .transform(lambda s: s.rolling(28, min_periods=2).std())
        .fillna(0.0)
    )

    # Calendar features (known in advance for forecast dates)
    df["is_weekend"] = df["weekday"].isin(["Saturday", "Sunday"]).astype(int)
    snap_ca = df.get("snap_ca", pd.Series(0, index=df.index)).fillna(0)
    snap_tx = df.get("snap_tx", pd.Series(0, index=df.index)).fillna(0)
    snap_wi = df.get("snap_wi", pd.Series(0, index=df.index)).fillna(0)
    df["snap_active"] = np.where(
        df["store_id"].str.startswith("CA"),
        snap_ca,
        np.where(df["store_id"].str.startswith("TX"), snap_tx, snap_wi),
    ).astype(int)
    df["has_event"] = df["event_name_1"].notna().astype(int)

    # Planned price features (Sec 2.4 assumption: planned prices known in advance; never zero-filled)
    df["pre_launch"] = df.get("pre_launch", pd.Series(False, index=df.index)).astype(int)
    price_roll_28 = grp["sell_price"].transform(lambda s: s.rolling(28, min_periods=1).mean())
    df["price_rel_mean_28"] = (df["sell_price"] / price_roll_28).replace([np.inf, -np.inf], np.nan)
    prev_price_7 = grp["sell_price"].shift(7)
    df["price_change_pct"] = ((df["sell_price"] - prev_price_7) / prev_price_7).replace([np.inf, -np.inf], np.nan)

    # Deterministic integer encodings (sorted alphabetically for reproducibility NFR-15)
    for col, out_col in (("store_id", "store_idx"), ("dept_id", "dept_idx"), ("item_id", "item_idx")):
        cats = sorted(df[col].astype(str).unique().tolist())
        mapping = {v: idx for idx, v in enumerate(cats)}
        df[out_col] = df[col].astype(str).map(mapping).astype(int)

    return df


def assert_no_future_leakage(
    panel_df: pd.DataFrame,
    cutoff_date: pd.Timestamp,
) -> None:
    """Automated leakage check (MLR-02): mutating future sales (> cutoff_date) must not alter features <= cutoff_date."""
    baseline = build_features(panel_df)
    perturbed_panel = panel_df.copy()
    perturbed_panel["date"] = pd.to_datetime(perturbed_panel["date"])
    future_mask = perturbed_panel["date"] > pd.Timestamp(cutoff_date)
    if not future_mask.any():
        return
    perturbed_panel.loc[future_mask, "units"] = perturbed_panel.loc[future_mask, "units"] + 9999.0
    perturbed = build_features(perturbed_panel)

    hist_mask = pd.to_datetime(baseline["date"]) <= pd.Timestamp(cutoff_date)
    check_cols = [
        "lag_1",
        "lag_7",
        "lag_14",
        "lag_28",
        "rolling_mean_7",
        "rolling_mean_28",
        "rolling_std_7",
        "rolling_std_28",
    ]
    lhs = baseline.loc[hist_mask, check_cols].reset_index(drop=True)
    rhs = perturbed.loc[hist_mask, check_cols].reset_index(drop=True)
    pd.testing.assert_frame_equal(lhs, rhs, check_exact=False, atol=1e-9)
