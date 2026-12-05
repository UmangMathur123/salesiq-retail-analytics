"""M5 ingestion, checksum versioning, demand classification, and idempotent DB load (FR-05, FR-08)."""

import datetime as dt
import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import Calendar, DailySale, Item, PipelineRun, Store, WeeklyPrice
from app.pipeline.validate import DataValidationError, validate_m5_frames
from sqlalchemy import delete
from sqlalchemy.orm import Session

logger = get_logger(__name__)


@dataclass
class IngestionResult:
    run_id: str
    data_version: str
    checksum: str
    series_count: int
    daily_rows: int
    price_rows: int
    max_date: dt.date


def compute_files_checksum(paths: list[Path]) -> str:
    """Compute combined SHA-256 checksum across raw input files."""
    hasher = hashlib.sha256()
    for p in sorted(paths, key=lambda x: x.name):
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
    return hasher.hexdigest()


def classify_demand_series(units: np.ndarray) -> str:
    """Classify a demand series using Syntetos-Boylan ADI and CV^2 thresholds (FR-14)."""
    non_zero = units[units > 0]
    if len(non_zero) == 0:
        return "intermittent"
    adi = len(units) / len(non_zero)
    mean_nz = float(np.mean(non_zero))
    cv2 = float(np.var(non_zero) / (mean_nz**2)) if mean_nz > 0 else 0.0
    if adi < 1.32 and cv2 < 0.49:
        return "smooth"
    if adi < 1.32 and cv2 >= 0.49:
        return "erratic"
    if adi >= 1.32 and cv2 < 0.49:
        return "intermittent"
    return "lumpy"


def build_weekly_price_table(
    prices_df: pd.DataFrame,
    calendar_df: pd.DataFrame,
    scoped_series: pd.DataFrame,
) -> pd.DataFrame:
    """Apply Sec 5.3 price rule: never zero-fill; flag pre-launch weeks and forward-fill post-launch gaps."""
    all_weeks = sorted(calendar_df["wm_yr_wk"].unique().tolist())
    series_keys = scoped_series[["store_id", "item_id"]].drop_duplicates()

    grid = series_keys.assign(_k=1).merge(pd.DataFrame({"wm_yr_wk": all_weeks, "_k": 1}), on="_k").drop(columns=["_k"])

    merged = grid.merge(
        prices_df[["store_id", "item_id", "wm_yr_wk", "sell_price"]],
        on=["store_id", "item_id", "wm_yr_wk"],
        how="left",
    ).sort_values(["store_id", "item_id", "wm_yr_wk"])

    first_valid_week = (
        merged.dropna(subset=["sell_price"]).groupby(["store_id", "item_id"])["wm_yr_wk"].min().rename("first_wk")
    )
    merged = merged.merge(first_valid_week, on=["store_id", "item_id"], how="left")
    merged["pre_launch"] = merged["first_wk"].isna() | (merged["wm_yr_wk"] < merged["first_wk"])
    merged["imputed"] = (~merged["pre_launch"]) & merged["sell_price"].isna()

    # Forward-fill only after launch week; pre-launch remains NaN/None
    merged["sell_price"] = merged.groupby(["store_id", "item_id"])["sell_price"].ffill()
    merged.loc[merged["pre_launch"], "sell_price"] = np.nan
    return merged.drop(columns=["first_wk"])


def ingest_m5_dataset(
    db: Session,
    raw_dir: Path | None = None,
    max_day_num: int | None = None,
    run_type: str = "ingest",
    workspace_id: str = "default",
) -> IngestionResult:
    """Validate and idempotently ingest M5 CSVs into PostgreSQL/SQLite.

    If validation fails, raises DataValidationError without altering live tables (NFR-05).
    """
    settings = get_settings()
    src_dir = raw_dir or settings.raw_path
    sales_path = src_dir / "sales_train_evaluation.csv"
    cal_path = src_dir / "calendar.csv"
    prices_path = src_dir / "sell_prices.csv"

    for p in (sales_path, cal_path, prices_path):
        if not p.exists():
            raise DataValidationError(f"Required input file not found: {p}")

    checksum = compute_files_checksum([sales_path, cal_path, prices_path])
    data_version = f"m5-{checksum[:12]}" + (f"-d{max_day_num}" if max_day_num else "")

    run = PipelineRun(
        workspace_id=workspace_id,
        type=run_type,
        status="running",
        data_version=data_version,
        checksum=checksum,
        scope_json={"stores": settings.stores_list, "categories": settings.categories_list},
    )
    db.add(run)
    db.commit()

    try:
        sales_df = pd.read_csv(sales_path)
        calendar_df = pd.read_csv(cal_path)
        prices_df = pd.read_csv(prices_path)

        # Validate raw inputs BEFORE filtering or touching live database tables
        validate_m5_frames(sales_df, calendar_df, prices_df)

        # Filter to configured scope (NFR-17)
        scoped_sales = sales_df[
            sales_df["store_id"].isin(settings.stores_list) & sales_df["cat_id"].isin(settings.categories_list)
        ].copy()
        if scoped_sales.empty:
            raise DataValidationError(
                f"No series match configured scope stores={settings.stores_list}, "
                f"categories={settings.categories_list}."
            )

        # Optional replay cutoff (FR-08: simulate daily operation by replaying up to d_N)
        d_cols = sorted(
            [c for c in scoped_sales.columns if c.startswith("d_") and c[2:].isdigit()],
            key=lambda x: int(x[2:]),
        )
        if max_day_num is not None:
            d_cols = [c for c in d_cols if int(c[2:]) <= max_day_num]
            if not d_cols:
                raise DataValidationError(f"No day columns <= d_{max_day_num}.")

        cal_scoped = calendar_df[calendar_df["d"].isin(d_cols)].copy()
        cal_scoped["date_obj"] = pd.to_datetime(cal_scoped["date"]).dt.date

        # Melt sales to one row per series per day (FR-05)
        id_vars = ["item_id", "dept_id", "cat_id", "store_id", "state_id"]
        long_sales = scoped_sales[id_vars + d_cols].melt(id_vars=id_vars, var_name="d", value_name="units")
        long_sales = long_sales.merge(cal_scoped[["d", "date_obj"]], on="d", how="inner")

        # Demand classification per series (FR-14)
        demand_classes: dict[str, str] = {}
        for item_id, grp in long_sales.groupby("item_id"):
            demand_classes[item_id] = classify_demand_series(grp["units"].to_numpy(dtype=float))

        # Build clean price table with pre-launch rule (Sec 5.3)
        scoped_prices = prices_df[
            prices_df["store_id"].isin(settings.stores_list)
            & prices_df["item_id"].isin(scoped_sales["item_id"].unique())
        ]
        weekly_prices = build_weekly_price_table(scoped_prices, cal_scoped, scoped_sales)

        # Idempotent replace within transaction (no duplicates on rerun, FR-08)
        db.execute(delete(DailySale).where(DailySale.workspace_id == workspace_id))
        db.execute(delete(WeeklyPrice).where(WeeklyPrice.workspace_id == workspace_id))
        db.execute(delete(Calendar).where(Calendar.workspace_id == workspace_id))
        db.execute(delete(Item).where(Item.workspace_id == workspace_id))
        db.execute(delete(Store).where(Store.workspace_id == workspace_id))

        for row in scoped_sales[["store_id", "state_id"]].drop_duplicates().itertuples(index=False):
            db.add(Store(workspace_id=workspace_id, store_id=row.store_id, state_id=row.state_id))

        for row in scoped_sales[["item_id", "dept_id", "cat_id"]].drop_duplicates().itertuples(index=False):
            db.add(
                Item(
                    workspace_id=workspace_id,
                    item_id=row.item_id,
                    dept_id=row.dept_id,
                    cat_id=row.cat_id,
                    demand_class=demand_classes.get(row.item_id, "smooth"),
                )
            )

        for row in cal_scoped.itertuples(index=False):
            db.add(
                Calendar(
                    workspace_id=workspace_id,
                    date=row.date_obj,
                    d=row.d,
                    wm_yr_wk=int(row.wm_yr_wk),
                    weekday=str(row.weekday),
                    wday=int(row.wday),
                    month=int(row.month),
                    year=int(row.year),
                    event_name_1=None if pd.isna(row.event_name_1) else str(row.event_name_1),
                    event_type_1=None if pd.isna(row.event_type_1) else str(row.event_type_1),
                    event_name_2=None if pd.isna(row.event_name_2) else str(row.event_name_2),
                    event_type_2=None if pd.isna(row.event_type_2) else str(row.event_type_2),
                    snap_ca=int(getattr(row, "snap_CA", 0) or 0),
                    snap_tx=int(getattr(row, "snap_TX", 0) or 0),
                    snap_wi=int(getattr(row, "snap_WI", 0) or 0),
                )
            )
        db.flush()

        sales_records = [
            {
                "workspace_id": workspace_id,
                "store_id": r.store_id,
                "item_id": r.item_id,
                "date": r.date_obj,
                "units": float(r.units),
            }
            for r in long_sales.itertuples(index=False)
        ]
        db.bulk_insert_mappings(DailySale, sales_records)

        price_records = [
            {
                "workspace_id": workspace_id,
                "store_id": r.store_id,
                "item_id": r.item_id,
                "wm_yr_wk": int(r.wm_yr_wk),
                "sell_price": None if pd.isna(r.sell_price) else float(r.sell_price),
                "pre_launch": bool(r.pre_launch),
                "imputed": bool(r.imputed),
            }
            for r in weekly_prices.itertuples(index=False)
        ]
        db.bulk_insert_mappings(WeeklyPrice, price_records)

        max_date = cal_scoped["date_obj"].max()
        run.status = "succeeded"
        run.finished_at = dt.datetime.now(dt.UTC)
        run.summary_json = {
            "series_count": int(scoped_sales.shape[0]),
            "daily_rows": len(sales_records),
            "price_rows": len(price_records),
            "max_date": max_date.isoformat(),
        }
        db.commit()

        logger.info(
            "m5_ingestion_succeeded",
            data_version=data_version,
            series_count=scoped_sales.shape[0],
            daily_rows=len(sales_records),
        )
        return IngestionResult(
            run_id=run.run_id,
            data_version=data_version,
            checksum=checksum,
            series_count=int(scoped_sales.shape[0]),
            daily_rows=len(sales_records),
            price_rows=len(price_records),
            max_date=max_date,
        )
    except Exception as exc:
        db.rollback()
        run.status = "failed"
        run.error_message = str(exc)
        run.finished_at = dt.datetime.now(dt.UTC)
        db.add(run)
        db.commit()
        logger.error("m5_ingestion_failed", error=str(exc))
        raise
