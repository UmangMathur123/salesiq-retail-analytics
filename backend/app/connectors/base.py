"""Abstract Connector plugin interface and capabilities (Data Connections)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class ConnectorCapabilities:
    """Declares what a connector supports."""

    source_type: str
    display_name: str
    group: str  # Files | Databases | Business software | Online stores | API and live feeds
    supports_incremental: bool = False
    supports_live: bool = False
    description: str = ""


@dataclass
class ConnectionTestResult:
    ok: bool
    message: str
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class SchemaDiscoveryResult:
    entities: list[dict[str, Any]]  # e.g. [{"name": "orders", "columns": [{"name": "date", "type": "date"}]}]
    suggested_mapping: dict[str, str] = field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class FetchResult:
    sales_df: pd.DataFrame
    items_df: pd.DataFrame | None = None
    stores_df: pd.DataFrame | None = None
    next_cursor: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class Connector(ABC):
    """Plugin interface every data source connector must implement."""

    capabilities: ConnectorCapabilities

    def __init__(self, config: dict[str, Any], credentials: dict[str, Any] | None = None) -> None:
        self.config = config
        self.credentials = credentials or {}

    @abstractmethod
    def test_connection(self) -> ConnectionTestResult:
        """Validate connectivity and permissions; return plain-language diagnostics."""

    @abstractmethod
    def discover_schema(self) -> SchemaDiscoveryResult:
        """Inspect source tables/sheets/files and return columns + sample rows."""

    @abstractmethod
    def fetch(self, since: str | None = None) -> FetchResult:
        """Fetch records (optionally incremental since cursor) without mutating source."""
