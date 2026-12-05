"""Strict M5 dataset validation rules (FR-06, NFR-05)."""

from collections.abc import Iterable
from dataclasses import dataclass, field

import pandas as pd


class DataValidationError(ValueError):
    """Raised when input files fail critical schema, key, or integrity checks."""


@dataclass
class ValidationReport:
    valid: bool
    sales_rows: int
    calendar_rows: int
    price_rows: int
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


REQUIRED_CALENDAR_COLS = {"date", "wm_yr_wk", "weekday", "wday", "month", "year", "d"}
REQUIRED_SALES_COLS = {"id", "item_id", "dept_id", "cat_id", "store_id", "state_id"}
REQUIRED_PRICE_COLS = {"store_id", "item_id", "wm_yr_wk", "sell_price"}


def _check_missing_cols(df: pd.DataFrame, required: Iterable[str], name: str) -> list[str]:
    missing = sorted(set(required) - set(df.columns))
    return [f"{name} missing required columns: {missing}"] if missing else []


def validate_m5_frames(
    sales_df: pd.DataFrame,
    calendar_df: pd.DataFrame,
    prices_df: pd.DataFrame,
) -> ValidationReport:
    """Validate M5 sales, calendar, and price DataFrames before any DB write."""
    errors: list[str] = []
    warnings: list[str] = []

    if sales_df.empty:
        errors.append("sales_train_evaluation.csv is empty.")
    if calendar_df.empty:
        errors.append("calendar.csv is empty.")
    if prices_df.empty:
        errors.append("sell_prices.csv is empty.")

    errors.extend(_check_missing_cols(sales_df, REQUIRED_SALES_COLS, "sales"))
    errors.extend(_check_missing_cols(calendar_df, REQUIRED_CALENDAR_COLS, "calendar"))
    errors.extend(_check_missing_cols(prices_df, REQUIRED_PRICE_COLS, "sell_prices"))

    if errors:
        raise DataValidationError("; ".join(errors))

    # Validate calendar dates, duplicates, and contiguous daily sequence (FR-06)
    cal_dates = pd.to_datetime(calendar_df["date"], errors="coerce")
    if cal_dates.isna().any():
        errors.append("calendar.csv contains invalid or missing dates.")
    if calendar_df["date"].duplicated().any():
        errors.append("calendar.csv contains duplicate dates.")
    if calendar_df["d"].duplicated().any():
        errors.append("calendar.csv contains duplicate 'd' identifiers.")

    if not cal_dates.isna().any():
        sorted_dates = cal_dates.sort_values().reset_index(drop=True)
        diffs = sorted_dates.diff().dropna()
        if (diffs != pd.Timedelta(days=1)).any():
            errors.append("calendar.csv contains date gaps.")

    # Validate sales keys, duplicates, d_ columns, missing values, and negative units
    if sales_df[["store_id", "item_id"]].isna().any().any():
        errors.append("sales contains null store_id or item_id values.")
    if sales_df.duplicated(subset=["store_id", "item_id"]).any():
        errors.append("sales contains duplicate (store_id, item_id) series keys.")

    d_cols = [c for c in sales_df.columns if c.startswith("d_") and c[2:].isdigit()]
    if not d_cols:
        errors.append("sales contains no daily 'd_*' columns.")
    else:
        cal_d_set = set(calendar_df["d"].astype(str))
        unknown_d = sorted(set(d_cols) - cal_d_set)
        if unknown_d:
            errors.append(f"sales has day columns missing from calendar.csv: {unknown_d[:5]}")

        numeric_block = sales_df[d_cols]
        if numeric_block.isna().any().any():
            errors.append("sales contains missing unit values in 'd_*' columns.")
        if (numeric_block < 0).any().any():
            errors.append("sales contains negative unit values, which are invalid.")

    # Validate prices keys, duplicates, and non-positive values
    if prices_df[["store_id", "item_id", "wm_yr_wk"]].isna().any().any():
        errors.append("sell_prices.csv contains null key fields.")
    if prices_df.duplicated(subset=["store_id", "item_id", "wm_yr_wk"]).any():
        errors.append("sell_prices.csv contains duplicate (store_id, item_id, wm_yr_wk) keys.")
    if prices_df["sell_price"].isna().any():
        errors.append("sell_prices.csv contains null sell_price rows.")
    if (prices_df["sell_price"] <= 0).any():
        errors.append("sell_prices.csv contains non-positive sell_price values (<= 0).")

    if errors:
        raise DataValidationError("; ".join(errors))

    return ValidationReport(
        valid=True,
        sales_rows=len(sales_df),
        calendar_rows=len(calendar_df),
        price_rows=len(prices_df),
        warnings=warnings,
    )
