"""Connector plugin exports and registry initialization."""

from app.connectors.base import (
    ConnectionTestResult,
    Connector,
    ConnectorCapabilities,
    FetchResult,
    SchemaDiscoveryResult,
)
from app.connectors.business_apps import (
    ERP_PRESET_TEMPLATES,
    GoogleSheetsConnector,
    ShopifyConnector,
    TallyExportConnector,
    WooCommerceConnector,
)
from app.connectors.file_upload import FileUploadConnector
from app.connectors.live_feeds import RestIngestConnector, WebhookPushConnector
from app.connectors.registry import ConnectorRegistry, register_connector
from app.connectors.sql_databases import MSSQLConnector, MySQLConnector, PostgresConnector

__all__ = [
    "ConnectionTestResult",
    "Connector",
    "ConnectorCapabilities",
    "ConnectorRegistry",
    "ERP_PRESET_TEMPLATES",
    "FetchResult",
    "FileUploadConnector",
    "GoogleSheetsConnector",
    "MSSQLConnector",
    "MySQLConnector",
    "PostgresConnector",
    "RestIngestConnector",
    "SchemaDiscoveryResult",
    "ShopifyConnector",
    "TallyExportConnector",
    "WebhookPushConnector",
    "WooCommerceConnector",
    "register_connector",
]
