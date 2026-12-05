"""Data validation, pre-launch price rule, idempotency, and feature leakage tests (FR-06..08, MLR-02)."""

from pathlib import Path

import pandas as pd
import pytest
from app.db.models import DailySale, WeeklyPrice
from app.db.session import SyncSessionLocal
from app.ml.pipeline import load_panel_from_db
from app.pipeline.features import assert_no_future_leakage
from app.pipeline.ingest import build_weekly_price_table, classify_demand_series, ingest_m5_dataset
from app.pipeline.validate import DataValidationError, validate_m5_frames


def test_validate_rejects_negative_sales_and_date_gaps(test_env_dir: Path):
    raw_dir = test_env_dir / "raw"
    sales = pd.read_csv(raw_dir / "sales_train_evaluation.csv")
    cal = pd.read_csv(raw_dir / "calendar.csv")
    prices = pd.read_csv(raw_dir / "sell_prices.csv")

    bad_sales = sales.copy()
    bad_sales.loc[0, "d_1"] = -5
    with pytest.raises(DataValidationError, match="negative unit"):
        validate_m5_frames(bad_sales, cal, prices)

    bad_cal = cal.drop(index=5).reset_index(drop=True)
    with pytest.raises(DataValidationError, match="date gaps"):
        validate_m5_frames(sales, bad_cal, prices)


def test_corrupted_file_leaves_previous_live_data_intact(test_env_dir: Path, tmp_path: Path):
    with SyncSessionLocal() as db:
        before_count = db.query(DailySale).count()
    assert before_count > 0

    bad_dir = tmp_path / "bad_m5"
    bad_dir.mkdir()
    raw_dir = test_env_dir / "raw"
    pd.read_csv(raw_dir / "calendar.csv").to_csv(bad_dir / "calendar.csv", index=False)
    pd.read_csv(raw_dir / "sell_prices.csv").to_csv(bad_dir / "sell_prices.csv", index=False)
    bad_sales = pd.read_csv(raw_dir / "sales_train_evaluation.csv")
    bad_sales.loc[0, "d_10"] = -1
    bad_sales.to_csv(bad_dir / "sales_train_evaluation.csv", index=False)

    with SyncSessionLocal() as db:
        with pytest.raises(DataValidationError):
            ingest_m5_dataset(db, raw_dir=bad_dir)
        after_count = db.query(DailySale).count()

    assert after_count == before_count


def test_pre_launch_price_never_filled_with_zero(test_env_dir: Path):
    with SyncSessionLocal() as db:
        pre_launch_rows = db.query(WeeklyPrice).filter(WeeklyPrice.pre_launch.is_(True)).all()
        assert len(pre_launch_rows) > 0
        for row in pre_launch_rows:
            assert row.sell_price is None

    # Direct unit test of price rule
    cal = pd.DataFrame({"wm_yr_wk": [101, 102, 103]})
    series = pd.DataFrame({"store_id": ["CA_1"], "item_id": ["ITEM_X"]})
    prices = pd.DataFrame({"store_id": ["CA_1"], "item_id": ["ITEM_X"], "wm_yr_wk": [103], "sell_price": [4.5]})
    res = build_weekly_price_table(prices, cal, series)
    assert bool(res.loc[res["wm_yr_wk"] == 101, "pre_launch"].iloc[0]) is True
    assert pd.isna(res.loc[res["wm_yr_wk"] == 101, "sell_price"].iloc[0])


def test_idempotent_rerun_creates_no_duplicates(test_env_dir: Path):
    raw_dir = test_env_dir / "raw"
    with SyncSessionLocal() as db:
        c1 = db.query(DailySale).count()
        ingest_m5_dataset(db, raw_dir=raw_dir)
        c2 = db.query(DailySale).count()
    assert c1 == c2


def test_feature_engineering_has_no_future_leakage(test_env_dir: Path):
    with SyncSessionLocal() as db:
        panel = load_panel_from_db(db)
    cutoff = panel["date"].max() - pd.Timedelta(days=14)
    assert_no_future_leakage(panel, cutoff)


def test_demand_classification_categories():
    import numpy as np

    assert classify_demand_series(np.full(50, 10.0)) == "smooth"
    assert classify_demand_series(np.array([0, 0, 0, 0, 5, 0, 0, 0, 0, 5] * 5)) == "intermittent"
