"""Data Connections REST API routes (/api/v1/connections, /uploads, /mappings, /datasets)."""

import datetime as dt
import hashlib
import hmac
import secrets
from pathlib import Path
from typing import Any

import pandas as pd
from app.api.deps import get_current_user, require_roles
from app.api.errors import APIError
from app.connectors import ERP_PRESET_TEMPLATES, ConnectorRegistry
from app.connectors.canonical import (
    apply_mapping_to_canonical,
    compute_quality_report,
    suggest_column_mapping,
)
from app.connectors.file_upload import (
    UnsafeOrMalformedFileError,
    read_uploaded_dataframe,
    store_and_inspect_upload,
)
from app.connectors.ingestion_service import ingest_canonical_dataframe
from app.core.crypto import decrypt_credentials, encrypt_credentials
from app.core.security import InMemoryRateLimiter, hash_token
from app.db.models import (
    ConnectionRun,
    DataConnection,
    Dataset,
    MappingTemplate,
    UploadRecord,
    User,
    UserRole,
    WorkspaceApiKey,
)
from app.db.session import SyncSessionLocal, get_db
from app.ml.pipeline import run_ml_pipeline
from app.pipeline.sync_flows import compute_next_run
from app.services.audit import record_audit
from fastapi import APIRouter, Depends, File, Header, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["data-connections"])

_upload_rate_limiter = InMemoryRateLimiter(max_attempts=30, window_seconds=300)


class ConnectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    connector_type: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, Any] = Field(default_factory=dict)
    schedule_mode: str = Field(default="manual", pattern="^(manual|hourly|daily)$")
    cursor_field: str | None = Field(default=None, max_length=64)


class ConnectionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    config: dict[str, Any] | None = None
    credentials: dict[str, Any] | None = None
    schedule_mode: str | None = Field(default=None, pattern="^(manual|hourly|daily)$")
    cursor_field: str | None = Field(default=None, max_length=64)


class MappingSaveRequest(BaseModel):
    connection_id: str | None = None
    upload_id: str | None = None
    template_name: str = Field(min_length=1, max_length=128)
    connector_type: str = "file_upload"
    mapping: dict[str, str]
    date_format: str | None = None
    wide_format: bool = False
    save_as_template: bool = True
    import_now: bool = True
    run_forecast: bool = False
    horizon: int = Field(default=28, ge=7, le=90)


def _connection_out(conn: DataConnection) -> dict[str, Any]:
    """Serialize DataConnection without ever exposing encrypted or plaintext credentials."""
    return {
        "connection_id": conn.connection_id,
        "workspace_id": conn.workspace_id,
        "name": conn.name,
        "connector_type": conn.connector_type,
        "group_name": conn.group_name,
        "config": conn.config_json,
        "has_credentials": bool(conn.encrypted_credentials),
        "status": conn.status,
        "schedule_mode": conn.schedule_mode,
        "cursor_field": conn.cursor_field,
        "cursor_value": conn.cursor_value,
        "last_sync_at": conn.last_sync_at.isoformat() if conn.last_sync_at else None,
        "next_run_at": conn.next_run_at.isoformat() if conn.next_run_at else None,
        "row_count": conn.row_count,
        "consecutive_failures": conn.consecutive_failures,
        "mapping_template_id": conn.mapping_template_id,
        "created_at": conn.created_at.isoformat(),
    }


def _plain_language_error(exc: Exception) -> str:
    """Translate technical errors into plain business language without raw stack traces."""
    msg = str(exc).lower()
    if "refused" in msg or "timed out" in msg or "timeout" in msg or "name or service" in msg:
        return "Could not reach the server. Check the host, port, and firewall settings."
    if "access denied" in msg or "authentication" in msg or "password" in msg:
        return "Sign-in to the data source failed. Verify the username, password, or token."
    if "private" in msg or "ssrf" in msg or "loopback" in msg:
        return "Connections to internal or private network addresses are blocked for security."
    if "select" in msg or "read-only" in msg or "write" in msg:
        return "Only a single read-only SELECT query is allowed on database connections."
    if isinstance(exc, (UnsafeOrMalformedFileError, ValueError)):
        return str(exc)
    return "Could not complete this data operation. Please verify your source settings and column mapping."


@router.get("/connections/catalog")
async def get_connector_catalog(
    _: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List available connector plugins grouped for the UI 'Add connection' modal."""
    caps = ConnectorRegistry.list_capabilities()
    return {
        "connectors": [
            {
                "source_type": c.source_type,
                "display_name": c.display_name,
                "group": c.group,
                "supports_incremental": c.supports_incremental,
                "supports_live": c.supports_live,
                "description": c.description,
            }
            for c in caps
        ]
    }


@router.get("/connections/templates/presets")
async def get_erp_preset_templates(
    _: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return built-in mapping templates for Tally, Busy, Marg, Zoho Inventory, and Odoo."""
    return {"presets": ERP_PRESET_TEMPLATES}


@router.get("/connections")
async def list_connections(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List data connections for the authenticated user's workspace (Viewer read-only allowed)."""
    rows = (
        (
            await db.execute(
                select(DataConnection)
                .where(DataConnection.workspace_id == user.workspace_id)
                .order_by(desc(DataConnection.created_at))
            )
        )
        .scalars()
        .all()
    )
    return {"items": [_connection_out(c) for c in rows]}


@router.post("/connections", status_code=status.HTTP_201_CREATED)
async def create_connection(
    payload: ConnectionCreateRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create a new workspace data connection with encrypted credentials (Analyst/Admin only)."""
    try:
        connector_cls = ConnectorRegistry.get(payload.connector_type)
    except KeyError as exc:
        raise APIError(status.HTTP_400_BAD_REQUEST, "unsupported_connector", str(exc)) from exc

    enc_creds = encrypt_credentials(payload.credentials)
    webhook_secret_plain = payload.credentials.get("webhook_secret") or (
        secrets.token_urlsafe(24) if payload.connector_type == "webhook_push" else ""
    )
    webhook_secret_enc = encrypt_credentials({"secret": webhook_secret_plain}) if webhook_secret_plain else ""
    conn = DataConnection(
        workspace_id=user.workspace_id,
        name=payload.name,
        connector_type=payload.connector_type,
        group_name=connector_cls.capabilities.group,
        config_json=payload.config,
        encrypted_credentials=enc_creds,
        webhook_secret_enc=webhook_secret_enc,
        schedule_mode=payload.schedule_mode,
        next_run_at=compute_next_run(payload.schedule_mode),
        cursor_field=payload.cursor_field,
        status="configured",
        created_by=user.user_id,
    )
    db.add(conn)
    await db.flush()
    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="connection_created",
        target=conn.connection_id,
        details={"name": conn.name, "type": conn.connector_type},
    )
    await db.commit()
    await db.refresh(conn)
    return _connection_out(conn)


@router.patch("/connections/{connection_id}")
async def update_connection(
    connection_id: str,
    payload: ConnectionUpdateRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Update connection configuration or credentials (Analyst/Admin only)."""
    conn = (
        await db.execute(
            select(DataConnection).where(
                DataConnection.connection_id == connection_id,
                DataConnection.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if not conn:
        raise APIError(status.HTTP_404_NOT_FOUND, "connection_not_found", "Connection not found.")

    if payload.name is not None:
        conn.name = payload.name
    if payload.config is not None:
        conn.config_json = payload.config
    if payload.credentials is not None:
        conn.encrypted_credentials = encrypt_credentials(payload.credentials)
    if payload.schedule_mode is not None:
        conn.schedule_mode = payload.schedule_mode
    if payload.cursor_field is not None:
        conn.cursor_field = payload.cursor_field
    conn.updated_at = dt.datetime.now(dt.UTC)

    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="connection_updated",
        target=conn.connection_id,
        details={"name": conn.name, "schedule_mode": conn.schedule_mode},
    )
    await db.commit()
    await db.refresh(conn)
    return _connection_out(conn)


@router.delete("/connections/{connection_id}")
async def delete_connection(
    connection_id: str,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Delete a workspace data connection (Analyst/Admin only)."""
    conn = (
        await db.execute(
            select(DataConnection).where(
                DataConnection.connection_id == connection_id,
                DataConnection.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if not conn:
        raise APIError(status.HTTP_404_NOT_FOUND, "connection_not_found", "Connection not found.")

    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="connection_deleted",
        target=conn.connection_id,
        details={"name": conn.name},
    )
    await db.delete(conn)
    await db.commit()
    return {"status": "deleted", "connection_id": connection_id}


async def _get_workspace_connection(db: AsyncSession, workspace_id: str, connection_id: str) -> DataConnection:
    conn = (
        await db.execute(
            select(DataConnection).where(
                DataConnection.connection_id == connection_id,
                DataConnection.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if not conn:
        raise APIError(status.HTTP_404_NOT_FOUND, "connection_not_found", "Connection not found.")
    return conn


@router.post("/connections/{connection_id}/test")
async def test_connection(
    connection_id: str,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Test connectivity and permissions for a saved connection."""
    conn = await _get_workspace_connection(db, user.workspace_id, connection_id)
    connector_cls = ConnectorRegistry.get(conn.connector_type)
    creds = decrypt_credentials(conn.encrypted_credentials)
    try:
        plugin = connector_cls(conn.config_json, creds)
        res = plugin.test_connection()
        conn.status = "connected" if res.ok else "error"
        await db.commit()
        return {
            "ok": res.ok,
            "message": res.message,
            "warnings": res.warnings,
            "details": res.details,
        }
    except Exception as exc:  # noqa: BLE001
        conn.status = "error"
        await db.commit()
        return {"ok": False, "message": _plain_language_error(exc), "warnings": [], "details": {}}


@router.get("/connections/{connection_id}/schema")
async def discover_connection_schema(
    connection_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Discover source tables/columns and suggest canonical mappings."""
    conn = await _get_workspace_connection(db, user.workspace_id, connection_id)
    connector_cls = ConnectorRegistry.get(conn.connector_type)
    creds = decrypt_credentials(conn.encrypted_credentials)
    try:
        plugin = connector_cls(conn.config_json, creds)
        schema_res = plugin.discover_schema()
        return {
            "entities": schema_res.entities,
            "suggested_mapping": schema_res.suggested_mapping,
            "sample_rows": schema_res.sample_rows,
        }
    except Exception as exc:  # noqa: BLE001
        raise APIError(status.HTTP_400_BAD_REQUEST, "schema_discovery_failed", _plain_language_error(exc)) from exc


@router.post("/connections/{connection_id}/sync")
async def sync_connection(
    connection_id: str,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Fetch records from a connection and ingest into the workspace canonical dataset."""
    conn = await _get_workspace_connection(db, user.workspace_id, connection_id)
    connector_cls = ConnectorRegistry.get(conn.connector_type)
    creds = decrypt_credentials(conn.encrypted_credentials)

    tmpl = None
    if conn.mapping_template_id:
        tmpl = (
            await db.execute(
                select(MappingTemplate).where(
                    MappingTemplate.template_id == conn.mapping_template_id,
                    MappingTemplate.workspace_id == user.workspace_id,
                )
            )
        ).scalar_one_or_none()

    try:
        plugin = connector_cls(conn.config_json, creds)
        fetch_res = plugin.fetch(since=conn.cursor_value)
        mapping = tmpl.mapping_json if tmpl else suggest_column_mapping(list(fetch_res.sales_df.columns))
        date_fmt = tmpl.date_format if tmpl else None
        wide_fmt = tmpl.wide_format if tmpl else False

        with SyncSessionLocal() as sdb:
            summary = ingest_canonical_dataframe(
                sdb,
                workspace_id=user.workspace_id,
                connection_id=conn.connection_id,
                raw_df=fetch_res.sales_df,
                mapping=mapping,
                date_format=date_fmt,
                wide_format=wide_fmt,
                cursor_before=conn.cursor_value,
                cursor_after=fetch_res.next_cursor,
            )

        conn.status = "connected"
        conn.last_sync_at = dt.datetime.now(dt.UTC)
        conn.row_count = summary["row_count"]
        conn.consecutive_failures = 0
        if fetch_res.next_cursor:
            conn.cursor_value = fetch_res.next_cursor

        await record_audit(
            db,
            workspace_id=user.workspace_id,
            user_id=user.user_id,
            action="connection_synced",
            target=conn.connection_id,
            details={"dataset_id": summary["dataset_id"], "rows_added": summary["rows_added"]},
        )
        await db.commit()
        return summary
    except Exception as exc:  # noqa: BLE001
        conn.status = "error"
        conn.consecutive_failures += 1
        await db.commit()
        raise APIError(status.HTTP_400_BAD_REQUEST, "sync_failed", _plain_language_error(exc)) from exc


@router.get("/connections/{connection_id}/runs")
async def list_connection_runs(
    connection_id: str,
    limit: int = Query(default=30, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List sync history runs for a connection."""
    await _get_workspace_connection(db, user.workspace_id, connection_id)
    rows = (
        (
            await db.execute(
                select(ConnectionRun)
                .where(
                    ConnectionRun.workspace_id == user.workspace_id,
                    ConnectionRun.connection_id == connection_id,
                )
                .order_by(desc(ConnectionRun.started_at))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "run_id": r.run_id,
                "status": r.status,
                "rows_added": r.rows_added,
                "rows_updated": r.rows_updated,
                "rows_rejected": r.rows_rejected,
                "errors": r.errors_json,
                "cursor_before": r.cursor_before,
                "cursor_after": r.cursor_after,
                "started_at": r.started_at.isoformat(),
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
            for r in rows
        ]
    }


@router.post("/uploads", status_code=status.HTTP_201_CREATED)
async def upload_file(
    file: UploadFile = File(...),
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Upload a CSV or Excel (.xlsx) file safely and auto-detect format, encoding, and mapping."""
    if not _upload_rate_limiter.check_and_record(f"upload:{user.workspace_id}:{user.user_id}"):
        raise APIError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "Too many uploads in a short period. Please wait a few minutes.",
        )

    content = await file.read()
    try:
        info = store_and_inspect_upload(
            workspace_id=user.workspace_id,
            original_filename=file.filename or "upload.csv",
            content=content,
        )
    except UnsafeOrMalformedFileError as exc:
        raise APIError(status.HTTP_400_BAD_REQUEST, "invalid_file", str(exc)) from exc

    conn = DataConnection(
        workspace_id=user.workspace_id,
        name=info["sanitized_name"],
        connector_type="file_upload",
        group_name="Files",
        config_json={
            "upload_id": info["upload_id"],
            "stored_path": info["stored_path"],
            "file_type": info["file_type"],
            "sanitized_name": info["sanitized_name"],
            "encoding": info["detected_encoding"],
            "delimiter": info["detected_delimiter"],
        },
        status="uploaded",
        created_by=user.user_id,
    )
    db.add(conn)
    await db.flush()

    rec = UploadRecord(
        upload_id=info["upload_id"],
        workspace_id=user.workspace_id,
        connection_id=conn.connection_id,
        stored_path=info["stored_path"],
        sanitized_name=info["sanitized_name"],
        file_type=info["file_type"],
        size_bytes=info["size_bytes"],
        sha256=info["sha256"],
        detected_encoding=info["detected_encoding"],
        detected_delimiter=info["detected_delimiter"],
        detected_date_format=info["detected_date_format"],
        is_wide_format=info["is_wide_format"],
        row_count=info["row_count"],
        columns_json=info["columns"],
        preview_json=info["preview"],
        status="preview_ready",
        created_by=user.user_id,
    )
    db.add(rec)
    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="connection_created",
        target=conn.connection_id,
        details={"file_name": info["sanitized_name"], "size_bytes": info["size_bytes"]},
    )
    await db.commit()

    return {
        "upload_id": rec.upload_id,
        "connection_id": conn.connection_id,
        "filename": rec.sanitized_name,
        "file_type": rec.file_type,
        "size_bytes": rec.size_bytes,
        "detected_encoding": rec.detected_encoding,
        "detected_delimiter": rec.detected_delimiter,
        "detected_date_format": rec.detected_date_format,
        "is_wide_format": rec.is_wide_format,
        "row_count": rec.row_count,
        "columns": rec.columns_json,
        "suggested_mapping": info["suggested_mapping"],
        "preview": rec.preview_json,
    }


@router.get("/uploads/{upload_id}/preview")
async def get_upload_preview(
    upload_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Retrieve first 20 rows and detected metadata for an uploaded file."""
    rec = (
        await db.execute(
            select(UploadRecord).where(
                UploadRecord.upload_id == upload_id,
                UploadRecord.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if not rec:
        raise APIError(status.HTTP_404_NOT_FOUND, "upload_not_found", "Upload not found.")
    return {
        "upload_id": rec.upload_id,
        "connection_id": rec.connection_id,
        "filename": rec.sanitized_name,
        "file_type": rec.file_type,
        "detected_encoding": rec.detected_encoding,
        "detected_delimiter": rec.detected_delimiter,
        "detected_date_format": rec.detected_date_format,
        "is_wide_format": rec.is_wide_format,
        "row_count": rec.row_count,
        "columns": rec.columns_json,
        "suggested_mapping": suggest_column_mapping(rec.columns_json),
        "preview": rec.preview_json,
    }


@router.get("/mappings")
async def list_mapping_templates(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List saved reusable mapping templates for this workspace."""
    rows = (
        (
            await db.execute(
                select(MappingTemplate)
                .where(MappingTemplate.workspace_id == user.workspace_id)
                .order_by(desc(MappingTemplate.created_at))
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "template_id": t.template_id,
                "name": t.name,
                "connector_type": t.connector_type,
                "mapping": t.mapping_json,
                "date_format": t.date_format,
                "wide_format": t.wide_format,
                "created_at": t.created_at.isoformat(),
            }
            for t in rows
        ]
    }


@router.put("/mappings")
async def save_mapping_and_optionally_import(
    payload: MappingSaveRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Save mapping template, run data-quality check, and import into a versioned Dataset."""
    template = None
    if payload.save_as_template:
        template = MappingTemplate(
            workspace_id=user.workspace_id,
            name=payload.template_name,
            connector_type=payload.connector_type,
            mapping_json=payload.mapping,
            date_format=payload.date_format,
            wide_format=payload.wide_format,
            created_by=user.user_id,
        )
        db.add(template)
        await db.flush()

    conn: DataConnection | None = None
    if payload.connection_id:
        conn = await _get_workspace_connection(db, user.workspace_id, payload.connection_id)
        if template:
            conn.mapping_template_id = template.template_id

    raw_df = None
    if payload.upload_id:
        up = (
            await db.execute(
                select(UploadRecord).where(
                    UploadRecord.upload_id == payload.upload_id,
                    UploadRecord.workspace_id == user.workspace_id,
                )
            )
        ).scalar_one_or_none()
        if not up:
            raise APIError(status.HTTP_404_NOT_FOUND, "upload_not_found", "Upload not found.")
        raw_df, _, _ = read_uploaded_dataframe(
            Path(up.stored_path),
            up.file_type,
            encoding=up.detected_encoding,
            delimiter=up.detected_delimiter,
        )
    elif conn is not None:
        connector_cls = ConnectorRegistry.get(conn.connector_type)
        creds = decrypt_credentials(conn.encrypted_credentials)
        plugin = connector_cls(conn.config_json, creds)
        raw_df = plugin.fetch(since=conn.cursor_value).sales_df

    await db.commit()

    if raw_df is None:
        return {
            "template_id": template.template_id if template else None,
            "imported": False,
        }

    try:
        canonical_df, ignored_pii = apply_mapping_to_canonical(
            raw_df,
            payload.mapping,
            date_format=payload.date_format,
            wide_format=payload.wide_format,
        )
    except ValueError as exc:
        raise APIError(status.HTTP_400_BAD_REQUEST, "invalid_mapping", str(exc)) from exc

    preview_report = compute_quality_report(canonical_df, ignored_pii=ignored_pii)
    if not payload.import_now:
        return {
            "template_id": template.template_id if template else None,
            "imported": False,
            "quality_report": preview_report.to_dict(),
        }

    if preview_report.verdict == "Not enough data":
        raise APIError(
            status.HTTP_400_BAD_REQUEST,
            "insufficient_data",
            "Data quality check failed: " + " ".join(preview_report.errors),
        )

    with SyncSessionLocal() as sdb:
        try:
            ingest_summary = ingest_canonical_dataframe(
                sdb,
                workspace_id=user.workspace_id,
                connection_id=conn.connection_id if conn else None,
                raw_df=raw_df,
                mapping=payload.mapping,
                date_format=payload.date_format,
                wide_format=payload.wide_format,
            )
        except ValueError as exc:
            raise APIError(status.HTTP_400_BAD_REQUEST, "import_failed", str(exc)) from exc

        forecast_summary = None
        if payload.run_forecast:
            from app.api.routes_workspaces import _populate_workspace_inventory_recommendations

            forecast_summary = run_ml_pipeline(
                sdb,
                data_version=f"ds-v{ingest_summary['version_num']}-{ingest_summary['checksum'][:8]}",
                retrain=True,
                auto_approve_if_first=True,
                workspace_id=user.workspace_id,
                horizon=payload.horizon,
            )
            _populate_workspace_inventory_recommendations(sdb, user.workspace_id)

    if conn:
        conn.status = "connected"
        conn.last_sync_at = dt.datetime.now(dt.UTC)
        conn.row_count = ingest_summary["row_count"]
        await record_audit(
            db,
            workspace_id=user.workspace_id,
            user_id=user.user_id,
            action="connection_synced",
            target=conn.connection_id,
            details={"dataset_id": ingest_summary["dataset_id"], "version": ingest_summary["version_num"]},
        )
        await db.commit()

    return {
        "template_id": template.template_id if template else None,
        "imported": True,
        "forecast_summary": forecast_summary,
        **ingest_summary,
    }


@router.get("/datasets")
async def list_datasets(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List versioned datasets for the user's workspace."""
    rows = (
        (
            await db.execute(
                select(Dataset).where(Dataset.workspace_id == user.workspace_id).order_by(desc(Dataset.version_num))
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "dataset_id": d.dataset_id,
                "connection_id": d.connection_id,
                "version_num": d.version_num,
                "checksum": d.checksum,
                "row_count": d.row_count,
                "series_count": d.series_count,
                "date_min": d.date_min,
                "date_max": d.date_max,
                "verdict": d.verdict,
                "data_fresh_as_of": d.data_fresh_as_of.isoformat(),
                "is_active": d.is_active,
                "created_at": d.created_at.isoformat(),
            }
            for d in rows
        ]
    }


@router.get("/datasets/{dataset_id}/quality-report")
async def get_dataset_quality_report(
    dataset_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return full data-quality report for a workspace dataset."""
    ds = (
        await db.execute(
            select(Dataset).where(Dataset.dataset_id == dataset_id, Dataset.workspace_id == user.workspace_id)
        )
    ).scalar_one_or_none()
    if not ds:
        raise APIError(status.HTTP_404_NOT_FOUND, "dataset_not_found", "Dataset not found.")
    return {
        "dataset_id": ds.dataset_id,
        "version_num": ds.version_num,
        "verdict": ds.verdict,
        "data_fresh_as_of": ds.data_fresh_as_of.isoformat(),
        "quality_report": ds.quality_report_json,
    }


# --- Phase 4: Workspace API Keys, Public REST Ingest & Signed Webhooks ---

_ingest_rate_limiter = InMemoryRateLimiter(max_attempts=60, window_seconds=60)
MAX_INGEST_BATCH_ROWS = 5000


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class SalesIngestRequest(BaseModel):
    records: list[dict[str, Any]] = Field(min_length=1)
    connection_id: str | None = None


def _validate_ingest_batch(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate each pushed sales row and return (valid_rows, per_row_errors)."""
    if len(records) > MAX_INGEST_BATCH_ROWS:
        raise APIError(
            status.HTTP_400_BAD_REQUEST,
            "batch_limit_exceeded",
            f"Batch exceeds maximum limit of {MAX_INGEST_BATCH_ROWS} records.",
        )

    valid_rows: list[dict[str, Any]] = []
    row_errors: list[dict[str, Any]] = []

    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            row_errors.append({"row_index": idx, "error": "Record must be a JSON object."})
            continue
        raw_date = str(rec.get("date") or "").strip()
        item_id = str(rec.get("item_id") or "").strip()
        store_id = str(rec.get("store_id") or "DEFAULT_STORE").strip() or "DEFAULT_STORE"
        raw_units = rec.get("units")

        try:
            dt.date.fromisoformat(raw_date[:10])
        except ValueError:
            row_errors.append({"row_index": idx, "error": f"Invalid ISO date '{raw_date}' (expected YYYY-MM-DD)."})
            continue

        if not item_id:
            row_errors.append({"row_index": idx, "error": "Missing item_id."})
            continue

        try:
            units_val = float(raw_units)
        except (TypeError, ValueError):
            row_errors.append({"row_index": idx, "error": f"Invalid numeric units '{raw_units}'."})
            continue

        if units_val < 0:
            row_errors.append({"row_index": idx, "error": f"Negative units ({units_val}) not allowed."})
            continue

        valid_rows.append(
            {
                "date": raw_date[:10],
                "store_id": store_id,
                "item_id": item_id,
                "units": units_val,
                "price": rec.get("price"),
                "revenue": rec.get("revenue"),
                "category": rec.get("category") or "GENERAL",
                "item_name": rec.get("item_name") or item_id,
                "store_name": rec.get("store_name") or store_id,
                "stock_on_hand": rec.get("stock_on_hand"),
                "open_orders": rec.get("open_orders"),
                "lead_time_days": rec.get("lead_time_days"),
            }
        )
    return valid_rows, row_errors


@router.get("/api-keys")
async def list_api_keys(
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List workspace API keys (never returns full secret or hash)."""
    rows = (
        (
            await db.execute(
                select(WorkspaceApiKey)
                .where(WorkspaceApiKey.workspace_id == user.workspace_id)
                .order_by(desc(WorkspaceApiKey.created_at))
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "key_id": k.key_id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "active": k.active,
                "created_at": k.created_at.isoformat(),
            }
            for k in rows
        ]
    }


@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create a workspace API key for /api/v1/ingest/sales or the local Tally agent."""
    raw_key = f"siq_{secrets.token_urlsafe(24)}"
    key_row = WorkspaceApiKey(
        workspace_id=user.workspace_id,
        name=payload.name,
        key_prefix=raw_key[:10],
        key_hash=hash_token(raw_key),
        active=True,
        created_by=user.user_id,
    )
    db.add(key_row)
    await record_audit(
        db,
        workspace_id=user.workspace_id,
        user_id=user.user_id,
        action="api_key_created",
        target=key_row.key_prefix,
        details={"name": payload.name},
    )
    await db.commit()
    return {
        "key_id": key_row.key_id,
        "name": key_row.name,
        "api_key": raw_key,
        "key_prefix": key_row.key_prefix,
    }


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    user: User = Depends(require_roles(UserRole.ANALYST, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Revoke an active workspace API key."""
    row = (
        await db.execute(
            select(WorkspaceApiKey).where(
                WorkspaceApiKey.key_id == key_id,
                WorkspaceApiKey.workspace_id == user.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if not row:
        raise APIError(status.HTTP_404_NOT_FOUND, "api_key_not_found", "API key not found.")
    row.active = False
    await db.commit()
    return {"status": "revoked", "key_id": key_id}


@router.post("/ingest/sales")
async def ingest_sales_push(
    payload: SalesIngestRequest,
    x_api_key: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Public REST ingestion endpoint authenticated by workspace API key (Phase 4)."""
    if not x_api_key:
        raise APIError(status.HTTP_401_UNAUTHORIZED, "api_key_required", "X-API-Key header is required.")

    key_row = (
        await db.execute(
            select(WorkspaceApiKey).where(
                WorkspaceApiKey.key_hash == hash_token(x_api_key),
                WorkspaceApiKey.active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not key_row:
        raise APIError(status.HTTP_401_UNAUTHORIZED, "invalid_api_key", "Invalid or revoked API key.")

    if not _ingest_rate_limiter.check_and_record(f"ingest:{key_row.workspace_id}"):
        raise APIError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "Ingestion rate limit exceeded; retry shortly.",
        )

    valid_rows, row_errors = _validate_ingest_batch(payload.records)
    if not valid_rows:
        return {
            "status": "rejected",
            "rows_accepted": 0,
            "rows_rejected": len(row_errors),
            "errors": row_errors,
        }

    df = pd.DataFrame(valid_rows)
    mapping = {c: c for c in df.columns}
    with SyncSessionLocal() as sdb:
        summary = ingest_canonical_dataframe(
            sdb,
            workspace_id=key_row.workspace_id,
            connection_id=payload.connection_id or f"api:{key_row.key_prefix}",
            raw_df=df,
            mapping=mapping,
            date_format="%Y-%m-%d",
        )

    return {
        "status": "partial" if row_errors else "succeeded",
        "workspace_id": key_row.workspace_id,
        "rows_accepted": len(valid_rows),
        "rows_rejected": len(row_errors),
        "errors": row_errors,
        "dataset_id": summary["dataset_id"],
        "version_num": summary["version_num"],
        "rows_added": summary["rows_added"],
        "rows_updated": summary["rows_updated"],
        "batch_note": "Forecasts are batch-updated after sync runs (not per-second real-time).",
    }


@router.post("/webhooks/{connection_id}")
async def receive_signed_webhook(
    connection_id: str,
    request: Request,
    x_salesiq_signature: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """HMAC-SHA256 signed webhook endpoint for push-based sales updates (Phase 4)."""
    conn = (
        await db.execute(select(DataConnection).where(DataConnection.connection_id == connection_id))
    ).scalar_one_or_none()
    if not conn or not conn.webhook_secret_enc:
        raise APIError(status.HTTP_404_NOT_FOUND, "webhook_not_found", "Webhook connection not found.")

    raw_body = await request.body()
    secret = decrypt_credentials(conn.webhook_secret_enc).get("secret", "")
    expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not x_salesiq_signature or not hmac.compare_digest(x_salesiq_signature.strip(), expected_sig):
        raise APIError(status.HTTP_401_UNAUTHORIZED, "invalid_signature", "Webhook HMAC signature invalid.")

    body_json = await request.json()
    records = body_json.get("records") if isinstance(body_json, dict) else None
    if not isinstance(records, list) or not records:
        raise APIError(status.HTTP_400_BAD_REQUEST, "invalid_payload", "Webhook payload must include 'records' list.")

    valid_rows, row_errors = _validate_ingest_batch(records)
    if not valid_rows:
        return {"status": "rejected", "rows_accepted": 0, "rows_rejected": len(row_errors), "errors": row_errors}

    df = pd.DataFrame(valid_rows)
    mapping = {c: c for c in df.columns}
    with SyncSessionLocal() as sdb:
        summary = ingest_canonical_dataframe(
            sdb,
            workspace_id=conn.workspace_id,
            connection_id=conn.connection_id,
            raw_df=df,
            mapping=mapping,
            date_format="%Y-%m-%d",
        )

    conn.status = "connected"
    conn.last_sync_at = dt.datetime.now(dt.UTC)
    conn.row_count = summary["row_count"]
    conn.consecutive_failures = 0
    await db.commit()

    return {
        "status": "partial" if row_errors else "succeeded",
        "rows_accepted": len(valid_rows),
        "rows_rejected": len(row_errors),
        "errors": row_errors,
        "dataset_id": summary["dataset_id"],
        "version_num": summary["version_num"],
        "rows_added": summary["rows_added"],
        "rows_updated": summary["rows_updated"],
    }
