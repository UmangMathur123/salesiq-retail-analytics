"""SQLAlchemy ORM models for SSIP / SalesIQ including multi-workspace and Data Connections tables."""

import datetime as dt
import enum
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for all SSIP tables."""


class UserRole(str, enum.Enum):
    VIEWER = "Viewer"
    ANALYST = "Analyst"
    ADMIN = "Admin"


class ModelStage(str, enum.Enum):
    CANDIDATE = "candidate"
    STAGING = "staging"
    PRODUCTION = "production"
    ARCHIVED = "archived"


class AlertStatus(str, enum.Enum):
    OPEN = "open"
    REVIEWED = "reviewed"
    DISMISSED = "dismissed"


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _uuid_str() -> str:
    return str(uuid.uuid4())


class Workspace(Base):
    __tablename__ = "workspaces"

    workspace_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=UserRole.VIEWER,
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Session(Base):
    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("workspace_id", "item_id", name="uq_items_ws_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dept_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    cat_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    demand_class: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (UniqueConstraint("workspace_id", "store_id", name="uq_stores_ws_store"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    state_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)


class Calendar(Base):
    __tablename__ = "calendar"
    __table_args__ = (
        UniqueConstraint("workspace_id", "date", name="uq_calendar_ws_date"),
        UniqueConstraint("workspace_id", "d", name="uq_calendar_ws_d"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    date: Mapped[dt.date] = mapped_column(Date, nullable=False, index=True)
    d: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    wm_yr_wk: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    weekday: Mapped[str] = mapped_column(String(16), nullable=False)
    wday: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    event_name_1: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type_1: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_name_2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type_2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snap_ca: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snap_tx: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snap_wi: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class DailySale(Base):
    __tablename__ = "daily_sales"
    __table_args__ = (
        Index(
            "ix_daily_sales_ws_store_item_date",
            "workspace_id",
            "store_id",
            "item_id",
            "date",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    date: Mapped[dt.date] = mapped_column(Date, nullable=False, index=True)
    units: Mapped[float] = mapped_column(Float, nullable=False)
    revenue: Mapped[float | None] = mapped_column(Float, nullable=True)


class WeeklyPrice(Base):
    __tablename__ = "weekly_prices"
    __table_args__ = (
        UniqueConstraint("workspace_id", "store_id", "item_id", "wm_yr_wk", name="uq_weekly_price_ws_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    wm_yr_wk: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    sell_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    pre_launch: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    imputed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    data_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ModelVersion(Base):
    __tablename__ = "model_versions"

    model_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("pipeline_runs.run_id"), nullable=False)
    model_family: Mapped[str] = mapped_column(String(64), nullable=False)
    mlflow_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    code_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    params_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    stage: Mapped[ModelStage] = mapped_column(
        Enum(ModelStage, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=ModelStage.CANDIDATE,
    )
    gate_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Forecast(Base):
    __tablename__ = "forecasts"
    __table_args__ = (
        Index(
            "ix_forecasts_ws_lookup",
            "workspace_id",
            "forecast_run_id",
            "level",
            "node_id",
            "target_date",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    forecast_run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(32), nullable=False)
    node_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    forecast_origin: Mapped[dt.date] = mapped_column(Date, nullable=False)
    model_version: Mapped[str] = mapped_column(ForeignKey("model_versions.model_version"), nullable=False)
    data_version: Mapped[str] = mapped_column(String(64), nullable=False)
    point: Mapped[float] = mapped_column(Float, nullable=False)
    q10: Mapped[float] = mapped_column(Float, nullable=False)
    q50: Mapped[float] = mapped_column(Float, nullable=False)
    q90: Mapped[float] = mapped_column(Float, nullable=False)
    raw_point: Mapped[float | None] = mapped_column(Float, nullable=True)
    explanations_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    is_live: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)


class Scenario(Base):
    __tablename__ = "scenarios"

    scenario_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class InventoryInput(Base):
    __tablename__ = "inventory_inputs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "scenario_id", "store_id", "item_id", name="uq_inventory_ws_input_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    scenario_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default")
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    on_hand: Mapped[float] = mapped_column(Float, nullable=False, default=40.0)
    on_order: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    lead_time_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    service_level: Mapped[float] = mapped_column(Float, nullable=False, default=0.95)
    ordering_cost: Mapped[float] = mapped_column(Float, nullable=False, default=25.0)
    holding_cost_per_unit_day: Mapped[float] = mapped_column(Float, nullable=False, default=0.05)
    stockout_cost_per_unit: Mapped[float] = mapped_column(Float, nullable=False, default=4.0)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    stock_is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    lead_time_is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    cost_is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Recommendation(Base):
    __tablename__ = "recommendations"

    recommendation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    scenario_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default")
    forecast_run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    safety_stock: Mapped[float] = mapped_column(Float, nullable=False)
    rop: Mapped[float] = mapped_column(Float, nullable=False)
    order_qty: Mapped[float] = mapped_column(Float, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Alert(Base):
    __tablename__ = "alerts"

    alert_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    entity: Mapped[str] = mapped_column(String(128), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[AlertStatus] = mapped_column(
        Enum(AlertStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=AlertStatus.OPEN,
    )
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    log_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    details_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    timestamp: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


class Job(Base):
    __tablename__ = "jobs"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=JobStatus.QUEUED,
    )
    parameters_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


# --- Data Connections Module Tables ---


class DataConnection(Base):
    __tablename__ = "data_connections"

    connection_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    connector_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    group_name: Mapped[str] = mapped_column(String(64), nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    encrypted_credentials: Mapped[str] = mapped_column(Text, nullable=False, default="")
    webhook_secret_enc: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="configured")
    schedule_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    cursor_field: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cursor_value: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_sync_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mapping_template_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class MappingTemplate(Base):
    __tablename__ = "mapping_templates"

    template_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    connector_type: Mapped[str] = mapped_column(String(64), nullable=False)
    mapping_json: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    date_format: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wide_format: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class UploadRecord(Base):
    __tablename__ = "uploads"

    upload_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    connection_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    stored_path: Mapped[str] = mapped_column(String(512), nullable=False)
    sanitized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    detected_encoding: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detected_delimiter: Mapped[str | None] = mapped_column(String(8), nullable=True)
    detected_date_format: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_wide_format: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    columns_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    preview_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="uploaded")
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Dataset(Base):
    __tablename__ = "datasets"

    dataset_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    connection_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    version_num: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    series_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    date_min: Mapped[str | None] = mapped_column(String(32), nullable=True)
    date_max: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="Ready")
    quality_report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    data_fresh_as_of: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ConnectionRun(Base):
    __tablename__ = "connection_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    connection_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    rows_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    cursor_before: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cursor_after: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkspaceApiKey(Base):
    __tablename__ = "workspace_api_keys"

    key_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, default="default", index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
