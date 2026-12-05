"""Application configuration driven by environment variables (NFR-17)."""

from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed settings for SSIP API, pipeline, and ML workers."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_name: str = "Smart Sales Intelligence Platform"
    api_v1_prefix: str = "/api/v1"
    secret_key: str = "dev-only-change-before-prod"
    session_ttl_hours: int = 24
    login_rate_limit_max: int = 10
    login_rate_limit_window_seconds: int = 300

    # Database & Redis
    database_url: str = "sqlite+aiosqlite:///./data/ssip.db"
    sync_database_url: str = "sqlite:///./data/ssip.db"
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 900

    # MLflow & Prefect
    mlflow_tracking_uri: str = "file:./mlruns"
    mlflow_experiment_name: str = "ssip-demand-forecasting"
    prefect_api_url: str = ""

    # Scope configuration (NFR-17: widen scope without code changes)
    scope_stores: str = "CA_1"
    scope_categories: str = "FOODS"
    forecast_horizon: int = 28
    random_seed: int = 42

    # Backtest windows (Sec 6.2; automatically adapt if shorter dataset is used in dev)
    eval_start_d: int = 1830
    eval_end_d: int = 1913
    test_start_d: int = 1914
    test_end_d: int = 1941

    # Paths & Data Connections
    data_raw_dir: str = "data/raw"
    data_processed_dir: str = "data/processed"
    artifacts_dir: str = "data/artifacts"
    uploads_dir: str = "data/uploads"
    max_upload_bytes: int = 25 * 1024 * 1024
    data_encryption_key: str = ""
    allow_private_db_hosts: bool = True
    allowed_db_hosts: str = ""
    db_query_timeout_seconds: int = 15
    db_max_rows: int = 250000

    # Optional AI Analyst LLM provider
    llm_provider: str = "none"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = 15
    llm_max_tool_calls: int = 5

    # Security & CORS
    cors_origins: str = "http://localhost:5173,http://localhost:3000"
    csrf_enabled: bool = True
    cookie_secure: bool = False
    frontend_dist_dir: str = ""
    auto_seed_users: bool = False

    # Drift / Alerting thresholds (Sec 9.3)
    error_alert_threshold_pct: float = 15.0
    anomaly_zscore_threshold: float = 2.5

    @model_validator(mode="after")
    def _normalize_db_urls(self) -> "Settings":
        db = self.database_url.strip()
        if db.startswith("postgres://"):
            db = "postgresql://" + db[len("postgres://") :]
        if db.startswith("postgresql://"):
            self.database_url = "postgresql+asyncpg://" + db[len("postgresql://") :]
            if "sync_database_url" not in self.model_fields_set:
                self.sync_database_url = "postgresql+psycopg://" + db[len("postgresql://") :]
        elif db.startswith("postgresql+asyncpg://") and "sync_database_url" not in self.model_fields_set:
            self.sync_database_url = "postgresql+psycopg://" + db[len("postgresql+asyncpg://") :]
        return self

    @property
    def stores_list(self) -> list[str]:
        return [s.strip() for s in self.scope_stores.split(",") if s.strip()]

    @property
    def categories_list(self) -> list[str]:
        return [c.strip() for c in self.scope_categories.split(",") if c.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def raw_path(self) -> Path:
        return Path(self.data_raw_dir)

    @property
    def processed_path(self) -> Path:
        return Path(self.data_processed_dir)

    @property
    def artifacts_path(self) -> Path:
        return Path(self.artifacts_dir)

    @property
    def uploads_path(self) -> Path:
        return Path(self.uploads_dir)

    @property
    def allowed_db_hosts_list(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_db_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
