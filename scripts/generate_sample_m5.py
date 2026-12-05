"""Generate realistic M5-compatible CSVs for local development and testing.

Produces sales_train_evaluation.csv, calendar.csv, and sell_prices.csv in the
target directory without committing raw data to git (SRS Constraint 2.3).
"""

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd


def generate_m5_sample(
    output_dir: Path,
    num_days: int = 420,
    seed: int = 42,
    stores: tuple[str, ...] = ("CA_1",),
) -> None:
    """Create deterministic M5-format CSV files covering smooth, erratic, intermittent, and lumpy SKUs."""
    rng = np.random.default_rng(seed)
    output_dir.mkdir(parents=True, exist_ok=True)

    start_date = dt.date(2015, 1, 1)
    dates = [start_date + dt.timedelta(days=i) for i in range(num_days)]

    cal_rows = []
    for idx, d_obj in enumerate(dates, start=1):
        # M5 week id format: 11101 + week index
        wm_yr_wk = 11500 + (idx - 1) // 7
        weekday = d_obj.strftime("%A")
        wday = ((d_obj.weekday() + 2) % 7) + 1  # Sat=1 .. Fri=7 in M5
        snap_ca = 1 if d_obj.day in (1, 2, 3, 5, 10) else 0
        event_1 = "SuperBowl" if (d_obj.month == 2 and d_obj.day == 1) else None
        event_type_1 = "Sporting" if event_1 else None
        if d_obj.month == 11 and d_obj.day == 26:
            event_1, event_type_1 = "Thanksgiving", "National"
        cal_rows.append(
            {
                "date": d_obj.isoformat(),
                "wm_yr_wk": wm_yr_wk,
                "weekday": weekday,
                "wday": wday,
                "month": d_obj.month,
                "year": d_obj.year,
                "d": f"d_{idx}",
                "event_name_1": event_1,
                "event_type_1": event_type_1,
                "event_name_2": None,
                "event_type_2": None,
                "snap_CA": snap_ca,
                "snap_TX": 0,
                "snap_WI": 0,
            }
        )
    calendar_df = pd.DataFrame(cal_rows)
    calendar_df.to_csv(output_dir / "calendar.csv", index=False)

    # 12 SKUs across FOODS_1, FOODS_2, FOODS_3 covering all 4 demand classes
    sku_specs = [
        ("FOODS_1_001", "FOODS_1", "FOODS", "smooth", 14.0, 2.8, 0),
        ("FOODS_1_002", "FOODS_1", "FOODS", "smooth", 9.5, 4.5, 0),
        ("FOODS_1_003", "FOODS_1", "FOODS", "erratic", 11.0, 6.2, 0),
        ("FOODS_1_004", "FOODS_1", "FOODS", "intermittent", 2.2, 3.5, 0),
        ("FOODS_2_001", "FOODS_2", "FOODS", "smooth", 18.0, 3.2, 0),
        ("FOODS_2_002", "FOODS_2", "FOODS", "erratic", 8.0, 5.4, 0),
        ("FOODS_2_003", "FOODS_2", "FOODS", "lumpy", 4.0, 7.5, 28),
        ("FOODS_2_004", "FOODS_2", "FOODS", "intermittent", 1.8, 4.0, 0),
        ("FOODS_3_001", "FOODS_3", "FOODS", "smooth", 22.0, 1.9, 0),
        ("FOODS_3_002", "FOODS_3", "FOODS", "smooth", 12.0, 2.4, 0),
        ("FOODS_3_003", "FOODS_3", "FOODS", "erratic", 10.0, 3.8, 0),
        ("FOODS_3_004", "FOODS_3", "FOODS", "lumpy", 3.5, 6.0, 0),
    ]

    weeks = sorted(calendar_df["wm_yr_wk"].unique())
    price_rows = []
    sales_rows = []
    d_cols = [f"d_{i}" for i in range(1, num_days + 1)]
    day_arr = np.arange(num_days)
    weekend_mask = calendar_df["weekday"].isin(["Saturday", "Sunday"]).to_numpy().astype(float)
    snap_arr = calendar_df["snap_CA"].to_numpy().astype(float)

    for store_id in stores:
        state_id = store_id.split("_")[0]
        for item_id, dept_id, cat_id, pattern, base_mean, base_price, launch_day in sku_specs:
            # Build weekly price schedule (some items have price promotions/changes)
            launch_wk_idx = launch_day // 7
            item_week_prices: dict[int, float] = {}
            for w_idx, wk in enumerate(weeks):
                if w_idx < launch_wk_idx:
                    continue
                step_change = 0.0
                if w_idx > len(weeks) // 3:
                    step_change = 0.20 if (hash(item_id) % 2 == 0) else -0.15
                promo_dip = -0.30 if (w_idx % 8 == 3 and base_price > 2.5) else 0.0
                p = round(max(0.75, base_price + step_change + promo_dip), 2)
                item_week_prices[wk] = p
                price_rows.append(
                    {
                        "store_id": store_id,
                        "item_id": item_id,
                        "wm_yr_wk": wk,
                        "sell_price": p,
                    }
                )

            daily_prices = np.array([item_week_prices.get(wk, base_price) for wk in calendar_df["wm_yr_wk"]])
            price_effect = np.exp(-0.35 * (daily_prices - base_price))
            seasonal = 1.0 + 0.18 * weekend_mask + 0.12 * snap_arr + 0.10 * np.sin(2 * np.pi * day_arr / 30.0)
            lam = base_mean * seasonal * price_effect

            if pattern == "smooth":
                units = rng.poisson(np.maximum(0.2, lam))
            elif pattern == "erratic":
                shape = 1.8
                scale = np.maximum(0.5, lam / shape)
                units = np.round(rng.gamma(shape, scale)).astype(int)
            elif pattern == "intermittent":
                active = rng.random(num_days) < 0.30
                units = np.where(active, rng.poisson(np.maximum(0.5, lam * 1.2)), 0)
            else:  # lumpy
                active = rng.random(num_days) < 0.22
                burst = rng.gamma(1.5, np.maximum(1.0, lam * 1.5))
                units = np.where(active, np.maximum(1, np.round(burst).astype(int)), 0)

            if launch_day > 0:
                units[:launch_day] = 0

            row = {
                "id": f"{item_id}_{store_id}_evaluation",
                "item_id": item_id,
                "dept_id": dept_id,
                "cat_id": cat_id,
                "store_id": store_id,
                "state_id": state_id,
            }
            for col_name, val in zip(d_cols, units, strict=True):
                row[col_name] = int(val)
            sales_rows.append(row)

    pd.DataFrame(price_rows).to_csv(output_dir / "sell_prices.csv", index=False)
    pd.DataFrame(sales_rows).to_csv(output_dir / "sales_train_evaluation.csv", index=False)
    print(
        f"Generated M5 sample dataset in {output_dir}: "
        f"{len(sales_rows)} series, {num_days} days, {len(price_rows)} weekly price rows."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate M5-compatible sample CSVs.")
    parser.add_argument("--output-dir", type=Path, default=Path("data/raw"))
    parser.add_argument("--days", type=int, default=420)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    generate_m5_sample(args.output_dir, num_days=args.days, seed=args.seed)


if __name__ == "__main__":
    main()
