"""Bootstrap SSIP: init DB, create dev users, ingest M5 sample data, train/score initial model, and populate default inventory advice."""

import argparse
import sys
from pathlib import Path

# Ensure backend/ is importable when invoked from repo root
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.models import Forecast, InventoryInput, Recommendation, User, UserRole  # noqa: E402
from app.db.session import SyncSessionLocal, init_db_sync  # noqa: E402
from app.ml.pipeline import run_ml_pipeline  # noqa: E402
from app.pipeline.ingest import ingest_m5_dataset  # noqa: E402
from app.services.inventory import compute_inventory_advice  # noqa: E402
from sqlalchemy import select  # noqa: E402


def seed_users(db) -> None:
    demo_users = [
        ("admin@ssip.example.com", "AdminPass123!", UserRole.ADMIN),
        ("analyst@ssip.example.com", "AnalystPass123!", UserRole.ANALYST),
        ("viewer@ssip.example.com", "ViewerPass123!", UserRole.VIEWER),
    ]
    for email, pwd, role in demo_users:
        existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if not existing:
            db.add(User(email=email, password_hash=hash_password(pwd), role=role, active=True))
    db.commit()


def seed_default_inventory_advice(db) -> None:
    live_forecasts = (
        db.execute(
            select(Forecast)
            .where(Forecast.is_live.is_(True), Forecast.level == "item")
            .order_by(Forecast.node_id, Forecast.target_date)
        )
        .scalars()
        .all()
    )
    if not live_forecasts:
        return

    grouped: dict[str, list[Forecast]] = {}
    for row in live_forecasts:
        grouped.setdefault(row.node_id, []).append(row)

    for idx, (node_id, rows) in enumerate(grouped.items()):
        store_id, item_id = node_id.split(":", 1)
        existing_inp = db.execute(
            select(InventoryInput).where(
                InventoryInput.scenario_id == "default",
                InventoryInput.store_id == store_id,
                InventoryInput.item_id == item_id,
            )
        ).scalar_one_or_none()
        # Deterministic simulated starting stock so some SKUs show high/medium/low risk
        on_hand = float(15 + (idx % 4) * 20)
        if not existing_inp:
            existing_inp = InventoryInput(
                scenario_id="default",
                store_id=store_id,
                item_id=item_id,
                on_hand=on_hand,
                on_order=0.0,
                lead_time_days=3,
                service_level=0.95,
                is_simulated=True,
            )
            db.add(existing_inp)

        advice = compute_inventory_advice(
            store_id=store_id,
            item_id=item_id,
            daily_points=[r.point for r in rows],
            daily_q10=[r.q10 for r in rows],
            daily_q90=[r.q90 for r in rows],
            on_hand=existing_inp.on_hand,
            on_order=existing_inp.on_order,
            lead_time_days=existing_inp.lead_time_days,
            service_level=existing_inp.service_level,
        )
        existing_rec = db.execute(
            select(Recommendation).where(
                Recommendation.scenario_id == "default",
                Recommendation.store_id == store_id,
                Recommendation.item_id == item_id,
            )
        ).scalar_one_or_none()
        if not existing_rec:
            db.add(
                Recommendation(
                    scenario_id="default",
                    forecast_run_id=rows[0].forecast_run_id,
                    store_id=store_id,
                    item_id=item_id,
                    safety_stock=advice.safety_stock,
                    rop=advice.rop,
                    order_qty=advice.order_qty,
                    risk_level=advice.risk_level,
                    is_simulated=True,
                )
            )
    db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap SSIP database and initial ML run.")
    parser.add_argument("--skip-ml", action="store_true", help="Only initialize DB and users.")
    args = parser.parse_args()

    init_db_sync()
    settings = get_settings()

    with SyncSessionLocal() as db:
        seed_users(db)
        if not args.skip_ml:
            sales_file = settings.raw_path / "sales_train_evaluation.csv"
            if sales_file.exists():
                ing = ingest_m5_dataset(db)
                summary = run_ml_pipeline(
                    db,
                    data_version=ing.data_version,
                    retrain=True,
                    auto_approve_if_first=True,
                )
                seed_default_inventory_advice(db)
                print("Bootstrap complete:", summary)
            else:
                print(
                    f"No raw dataset at {sales_file}. Users seeded; "
                    "run scripts/generate_sample_m5.py first to ingest data."
                )


if __name__ == "__main__":
    main()
