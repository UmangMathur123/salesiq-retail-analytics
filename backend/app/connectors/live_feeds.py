"""Phase 4 Live Feed Connectors (REST Ingest API and HMAC-Signed Webhook)."""

import pandas as pd

from app.connectors.base import (
    ConnectionTestResult,
    Connector,
    ConnectorCapabilities,
    FetchResult,
    SchemaDiscoveryResult,
)
from app.connectors.registry import register_connector


@register_connector
class RestIngestConnector(Connector):
    """Push-based REST API ingestion connector (POST /api/v1/ingest/sales)."""

    capabilities = ConnectorCapabilities(
        source_type="rest_ingest",
        display_name="REST Ingestion API",
        group="API and live feeds",
        supports_incremental=True,
        supports_live=True,
        description="Push sales batches from POS, ERP, or local agents via POST /api/v1/ingest/sales.",
    )

    def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(
            ok=True,
            message="REST Ingestion endpoint (/api/v1/ingest/sales) is active with API-key auth.",
        )

    def discover_schema(self) -> SchemaDiscoveryResult:
        cols = [
            {"name": "date", "type": "date"},
            {"name": "store_id", "type": "string"},
            {"name": "item_id", "type": "string"},
            {"name": "units", "type": "number"},
            {"name": "price", "type": "number"},
            {"name": "revenue", "type": "number"},
        ]
        return SchemaDiscoveryResult(
            entities=[{"name": "ingest_payload", "columns": cols}],
            suggested_mapping={c["name"]: c["name"] for c in cols},
            sample_rows=[],
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        return FetchResult(sales_df=pd.DataFrame())


@register_connector
class WebhookPushConnector(Connector):
    """Push-based HMAC-signed webhook connector (POST /api/v1/webhooks/{connection_id})."""

    capabilities = ConnectorCapabilities(
        source_type="webhook_push",
        display_name="Signed Webhook",
        group="API and live feeds",
        supports_incremental=True,
        supports_live=True,
        description="Receive HMAC-SHA256 signed sales updates pushed from external systems.",
    )

    def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(
            ok=True,
            message="Webhook endpoint is active and requires X-SalesIQ-Signature (HMAC-SHA256).",
        )

    def discover_schema(self) -> SchemaDiscoveryResult:
        return RestIngestConnector(self.config, self.credentials).discover_schema()

    def fetch(self, since: str | None = None) -> FetchResult:
        return FetchResult(sales_df=pd.DataFrame())
