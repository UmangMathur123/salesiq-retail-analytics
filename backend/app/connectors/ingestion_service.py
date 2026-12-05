"""Canonical dataset ingestion service shared by all connectors (versioned, workspace-isolated, idempotent)."""

import datetime as dt
from typing import Any

import pandas as pd
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.connectors.canonical import (
    apply_mapping_to_canonical,
    compute_dataframe_checksum,
    compute_quality_report,
)
from app.db.models import (
    Calendar,
    ConnectionRun,
    DailySale,
    Dataset,
    InventoryInput,
    Item,
    Store,
    WeeklyPrice,
)
from app.pipeline.ingest import classify_demand_series


def _week_id_for_date(d: dt.date) -> int:
    iso = d.isocalendar()
    return iso.year * 100 + iso.week


def ingest_canonical_dataframe(
    db: Session,
    *,
    workspace_id: str,
    connection_id: str | None,
    raw_df: pd.DataFrame,
    mapping: dict[str, str],
    date_format: str | None = None,
    wide_format: bool = False,
    replace_existing: bool = False,
    cursor_before: str | None = None,
    cursor_after: str | None = None,
) -> dict[str, Any]:
    """Normalize arbitrary source DataFrame -> canonical schema -> quality report -> versioned DB load.

    - Re-uploads / re-syncs create a NEW Dataset version_num (never overwrite history metadata).
    - Upserts daily sales idempotently by (workspace_id, store_id, item_id, date), handling
      late/corrected past records by updating values for affected dates without duplicates.
    """
    run = ConnectionRun(
        workspace_id=workspace_id,
        connection_id=connection_id or "manual",
        status="running",
        cursor_before=cursor_before,
    )
    db.add(run)
    db.commit()

    try:
        canonical_df, ignored_pii = apply_mapping_to_canonical(
            raw_df, mapping, date_format=date_format, wide_format=wide_format
        )
        report = compute_quality_report(canonical_df, ignored_pii=ignored_pii)

        # Filter rows with valid dates/items/units for ingestion
        clean = canonical_df.dropna(subset=["date", "item_id", "units"]).copy()
        clean["units"] = clean["units"].clip(lower=0.0)
        clean = clean[clean["item_id"] != ""]

        if report.verdict == "Not enough data" and clean.empty:
            raise ValueError("; ".join(report.errors) or "Not enough valid rows to import.")

        # Aggregate duplicate (date, store_id, item_id) rows deterministically
        agg_dict: dict[str, Any] = {
            "units": "sum",
            "store_name": "last",
            "item_name": "last",
            "category": "last",
            "price": "mean",
            "revenue": lambda s: s.sum(min_count=1),
            "cost": "mean",
            "stock_on_hand": "last",
            "open_orders": "last",
            "lead_time_days": "last",
            "promotion": "last",
        }
        grouped = clean.groupby(["date", "store_id", "item_id"], as_index=False).agg(agg_dict)

        checksum = compute_dataframe_checksum(grouped[["date", "store_id", "item_id", "units"]])
        max_ver = (
            db.execute(select(func.max(Dataset.version_num)).where(Dataset.workspace_id == workspace_id)).scalar_one()
            or 0
        )

        # Deactivate prior active datasets only when writing a new active version
        db.execute(update(Dataset).where(Dataset.workspace_id == workspace_id).values(is_active=False))

        now = dt.datetime.now(dt.UTC)
        dataset = Dataset(
            workspace_id=workspace_id,
            connection_id=connection_id,
            version_num=int(max_ver) + 1,
            checksum=checksum,
            row_count=int(len(grouped)),
            series_count=report.series_count,
            date_min=report.date_min,
            date_max=report.date_max,
            verdict=report.verdict,
            quality_report_json=report.to_dict(),
            data_fresh_as_of=now,
            is_active=True,
        )
        db.add(dataset)

        if replace_existing:
            db.query(DailySale).filter(DailySale.workspace_id == workspace_id).delete()
            db.query(WeeklyPrice).filter(WeeklyPrice.workspace_id == workspace_id).delete()
            db.query(Calendar).filter(Calendar.workspace_id == workspace_id).delete()
            db.query(Item).filter(Item.workspace_id == workspace_id).delete()
            db.query(Store).filter(Store.workspace_id == workspace_id).delete()

        # Upsert Stores
        existing_stores = {
            s.store_id: s for s in db.execute(select(Store).where(Store.workspace_id == workspace_id)).scalars().all()
        }
        for s_row in grouped[["store_id", "store_name"]].drop_duplicates().itertuples(index=False):
            if s_row.store_id in existing_stores:
                existing_stores[s_row.store_id].name = s_row.store_name
            else:
                st = Store(
                    workspace_id=workspace_id,
                    store_id=s_row.store_id,
                    name=s_row.store_name,
                    state_id=s_row.store_id[:2].upper() if len(s_row.store_id) >= 2 else "NA",
                )
                db.add(st)
                existing_stores[s_row.store_id] = st

        # Upsert Items + demand classification
        demand_classes = {
            item_id: classify_demand_series(grp["units"].to_numpy(dtype=float))
            for item_id, grp in grouped.groupby("item_id")
        }
        existing_items = {
            it.item_id: it for it in db.execute(select(Item).where(Item.workspace_id == workspace_id)).scalars().all()
        }
        for i_row in (
            grouped[["item_id", "item_name", "category", "cost"]]
            .drop_duplicates(subset=["item_id"])
            .itertuples(index=False)
        ):
            cost_val = None if pd.isna(i_row.cost) else float(i_row.cost)
            if i_row.item_id in existing_items:
                it_obj = existing_items[i_row.item_id]
                it_obj.name = i_row.item_name
                it_obj.cat_id = i_row.category
                it_obj.dept_id = i_row.category
                if cost_val is not None:
                    it_obj.cost = cost_val
                it_obj.demand_class = demand_classes.get(i_row.item_id, "smooth")
            else:
                it_obj = Item(
                    workspace_id=workspace_id,
                    item_id=i_row.item_id,
                    name=i_row.item_name,
                    dept_id=i_row.category,
                    cat_id=i_row.category,
                    cost=cost_val,
                    demand_class=demand_classes.get(i_row.item_id, "smooth"),
                )
                db.add(it_obj)
                existing_items[i_row.item_id] = it_obj

        # Upsert Calendar (contiguous daily span so lag/rolling features never skip gaps)
        min_d = min(grouped["date"])
        max_d = max(grouped["date"])
        existing_cal = {
            c.date: c for c in db.execute(select(Calendar).where(Calendar.workspace_id == workspace_id)).scalars().all()
        }
        promo_by_date = grouped.dropna(subset=["promotion"]).groupby("date")["promotion"].first().to_dict()
        next_d_num = len(existing_cal) + 1
        span_days = (max_d - min_d).days + 1
        for offset in range(span_days):
            d_obj = min_d + dt.timedelta(days=offset)
            if d_obj in existing_cal:
                if d_obj in promo_by_date:
                    existing_cal[d_obj].event_name_1 = str(promo_by_date[d_obj])[:64]
                continue
            c_obj = Calendar(
                workspace_id=workspace_id,
                date=d_obj,
                d=f"d_{next_d_num}",
                wm_yr_wk=_week_id_for_date(d_obj),
                weekday=d_obj.strftime("%A"),
                wday=((d_obj.weekday() + 2) % 7) + 1,
                month=d_obj.month,
                year=d_obj.year,
                event_name_1=str(promo_by_date[d_obj])[:64] if d_obj in promo_by_date else None,
            )
            db.add(c_obj)
            existing_cal[d_obj] = c_obj
            next_d_num += 1
        db.flush()

        # Idempotent Upsert DailySale (handles late/corrected past dates cleanly)
        existing_sales = {
            (s.store_id, s.item_id, s.date): s
            for s in db.execute(select(DailySale).where(DailySale.workspace_id == workspace_id)).scalars().all()
        }
        rows_added = 0
        rows_updated = 0
        for r in grouped.itertuples(index=False):
            key = (r.store_id, r.item_id, r.date)
            rev_val = None if pd.isna(r.revenue) else float(r.revenue)
            if rev_val is None and not pd.isna(r.price):
                rev_val = float(r.units) * float(r.price)
            if key in existing_sales:
                existing_sales[key].units = float(r.units)
                existing_sales[key].revenue = rev_val
                rows_updated += 1
            else:
                db.add(
                    DailySale(
                        workspace_id=workspace_id,
                        store_id=r.store_id,
                        item_id=r.item_id,
                        date=r.date,
                        units=float(r.units),
                        revenue=rev_val,
                    )
                )
                rows_added += 1

        # Upsert WeeklyPrice when price or revenue/units is supplied
        existing_prices = {
            (p.store_id, p.item_id, p.wm_yr_wk): p
            for p in db.execute(select(WeeklyPrice).where(WeeklyPrice.workspace_id == workspace_id)).scalars().all()
        }
        grouped["wm_yr_wk"] = grouped["date"].map(_week_id_for_date)
        for r in grouped.itertuples(index=False):
            p_val = None if pd.isna(r.price) else float(r.price)
            if p_val is None and not pd.isna(r.revenue) and float(r.units) > 0:
                p_val = float(r.revenue) / float(r.units)
            if p_val is None or p_val <= 0:
                continue
            pkey = (r.store_id, r.item_id, int(r.wm_yr_wk))
            if pkey in existing_prices:
                existing_prices[pkey].sell_price = round(p_val, 4)
                existing_prices[pkey].pre_launch = False
            else:
                wp = WeeklyPrice(
                    workspace_id=workspace_id,
                    store_id=r.store_id,
                    item_id=r.item_id,
                    wm_yr_wk=int(r.wm_yr_wk),
                    sell_price=round(p_val, 4),
                    pre_launch=False,
                    imputed=False,
                )
                db.add(wp)
                existing_prices[pkey] = wp

        # Phase 5 Inventory real inputs vs Simulated marking:
        # Update real stock_on_hand / open_orders / lead_time_days / cost where supplied
        latest_inv = grouped.sort_values("date").groupby(["store_id", "item_id"], as_index=False).last()
        existing_inv = {
            (iv.store_id, iv.item_id): iv
            for iv in db.execute(
                select(InventoryInput).where(
                    InventoryInput.workspace_id == workspace_id,
                    InventoryInput.scenario_id == "default",
                )
            )
            .scalars()
            .all()
        }
        for r in latest_inv.itertuples(index=False):
            has_stock = not pd.isna(r.stock_on_hand)
            has_orders = not pd.isna(r.open_orders)
            has_lt = not pd.isna(r.lead_time_days)
            has_cost = not pd.isna(r.cost)
            if not (has_stock or has_orders or has_lt or has_cost):
                continue
            iv = existing_inv.get((r.store_id, r.item_id))
            if not iv:
                iv = InventoryInput(
                    workspace_id=workspace_id,
                    scenario_id="default",
                    store_id=r.store_id,
                    item_id=r.item_id,
                )
                db.add(iv)
            if has_stock:
                iv.on_hand = max(0.0, float(r.stock_on_hand))
                iv.stock_is_simulated = False
            if has_orders:
                iv.on_order = max(0.0, float(r.open_orders))
            if has_lt:
                iv.lead_time_days = max(1, int(round(float(r.lead_time_days))))
                iv.lead_time_is_simulated = False
            if has_cost:
                iv.holding_cost_per_unit_day = round(max(0.01, float(r.cost) * 0.002), 4)
                iv.cost_is_simulated = False
            iv.is_simulated = iv.stock_is_simulated or iv.lead_time_is_simulated or iv.cost_is_simulated

        run.status = "succeeded"
        run.rows_added = rows_added
        run.rows_updated = rows_updated
        run.cursor_after = cursor_after or report.date_max
        run.finished_at = now
        db.commit()

        return {
            "dataset_id": dataset.dataset_id,
            "version_num": dataset.version_num,
            "checksum": dataset.checksum,
            "row_count": dataset.row_count,
            "series_count": dataset.series_count,
            "verdict": dataset.verdict,
            "quality_report": report.to_dict(),
            "rows_added": rows_added,
            "rows_updated": rows_updated,
            "run_id": run.run_id,
        }
    except Exception as exc:
        db.rollback()
        run.status = "failed"
        run.errors_json = [{"error": str(exc)}]
        run.finished_at = dt.datetime.now(dt.UTC)
        db.add(run)
        db.commit()
        raise
