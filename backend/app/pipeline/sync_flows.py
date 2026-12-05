"""Phase 4 Prefect sync flows: per-connection schedules, failure alerts, and batch forecast refresh."""

import datetime as dt
from typing import Any

from app.connectors import ConnectorRegistry
from app.connectors.canonical import suggest_column_mapping
from app.connectors.ingestion_service import ingest_canonical_dataframe
from app.core.crypto import decrypt_credentials
from app.core.logging import get_logger
from app.db.models import Alert, DataConnection, MappingTemplate
from app.db.session import SyncSessionLocal
from prefect import flow, task
from sqlalchemy import select

logger = get_logger(__name__)

REPEATED_FAILURE_THRESHOLD = 3


def compute_next_run(schedule_mode: str, now: dt.datetime | None = None) -> dt.datetime | None:
    """Compute next UTC run timestamp for hourly or daily sync schedules."""
    ref = now or dt.datetime.now(dt.UTC)
    if schedule_mode == "hourly":
        return ref + dt.timedelta(hours=1)
    if schedule_mode == "daily":
        return ref + dt.timedelta(days=1)
    return None


def run_sync_connection(connection_id: str) -> dict[str, Any]:
    """Execute one incremental, idempotent connection sync and raise alert on repeated failures."""
    with SyncSessionLocal() as db:
        conn = db.execute(
            select(DataConnection).where(DataConnection.connection_id == connection_id)
        ).scalar_one_or_none()
        if not conn:
            raise ValueError(f"Connection '{connection_id}' not found.")

        now = dt.datetime.now(dt.UTC)
        try:
            connector_cls = ConnectorRegistry.get(conn.connector_type)
            creds = decrypt_credentials(conn.encrypted_credentials)
            plugin = connector_cls(conn.config_json, creds)
            fetch_res = plugin.fetch(since=conn.cursor_value)

            if fetch_res.sales_df.empty:
                conn.status = "connected"
                conn.last_sync_at = now
                conn.next_run_at = compute_next_run(conn.schedule_mode, now)
                conn.consecutive_failures = 0
                db.commit()
                return {"connection_id": connection_id, "rows_added": 0, "rows_updated": 0}

            tmpl = None
            if conn.mapping_template_id:
                tmpl = db.execute(
                    select(MappingTemplate).where(
                        MappingTemplate.template_id == conn.mapping_template_id,
                        MappingTemplate.workspace_id == conn.workspace_id,
                    )
                ).scalar_one_or_none()

            mapping = tmpl.mapping_json if tmpl else suggest_column_mapping(list(fetch_res.sales_df.columns))
            summary = ingest_canonical_dataframe(
                db,
                workspace_id=conn.workspace_id,
                connection_id=conn.connection_id,
                raw_df=fetch_res.sales_df,
                mapping=mapping,
                date_format=tmpl.date_format if tmpl else None,
                wide_format=tmpl.wide_format if tmpl else False,
                cursor_before=conn.cursor_value,
                cursor_after=fetch_res.next_cursor,
            )

            conn.status = "connected"
            conn.last_sync_at = now
            conn.next_run_at = compute_next_run(conn.schedule_mode, now)
            conn.row_count = summary["row_count"]
            conn.consecutive_failures = 0
            if fetch_res.next_cursor:
                conn.cursor_value = fetch_res.next_cursor
            db.commit()
            return summary
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            conn = db.execute(select(DataConnection).where(DataConnection.connection_id == connection_id)).scalar_one()
            conn.status = "error"
            conn.consecutive_failures += 1
            conn.next_run_at = compute_next_run(conn.schedule_mode, now)
            if conn.consecutive_failures >= REPEATED_FAILURE_THRESHOLD:
                db.add(
                    Alert(
                        workspace_id=conn.workspace_id,
                        type="sync_failure",
                        severity="high",
                        entity=conn.name,
                        message=(
                            f"Data connection '{conn.name}' failed {conn.consecutive_failures} consecutive times. "
                            "Check credentials or source availability."
                        ),
                        details_json={"connection_id": conn.connection_id, "error": str(exc)},
                    )
                )
            db.commit()
            logger.error("scheduled_sync_failed", connection_id=connection_id, error=str(exc))
            return {"connection_id": connection_id, "error": str(exc), "failures": conn.consecutive_failures}


@task(name="sync-single-connection", retries=0)
def sync_single_connection_task(connection_id: str) -> dict[str, Any]:
    """Prefect task wrapper for run_sync_connection."""
    return run_sync_connection(connection_id)


def run_scheduled_sync_sweep(use_prefect_tasks: bool = False) -> list[dict[str, Any]]:
    """Run all due hourly/daily connections."""
    now = dt.datetime.now(dt.UTC)
    with SyncSessionLocal() as db:
        due_ids = [
            c.connection_id
            for c in db.execute(select(DataConnection).where(DataConnection.schedule_mode.in_(["hourly", "daily"])))
            .scalars()
            .all()
            if c.next_run_at is None
            or (c.next_run_at.replace(tzinfo=dt.UTC) if c.next_run_at.tzinfo is None else c.next_run_at) <= now
        ]
    runner = sync_single_connection_task if use_prefect_tasks else run_sync_connection
    return [runner(cid) for cid in due_ids]


@flow(name="salesiq-sync-sweep")
def scheduled_sync_sweep_flow() -> list[dict[str, Any]]:
    """Prefect flow orchestrating scheduled hourly/daily connection syncs."""
    return run_scheduled_sync_sweep(use_prefect_tasks=True)
