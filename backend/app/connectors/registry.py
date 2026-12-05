"""Plugin registry for Data Connection connectors."""

from app.connectors.base import Connector, ConnectorCapabilities


class ConnectorRegistry:
    """Central registry so new connector plugins register without modifying core code."""

    _registry: dict[str, type[Connector]] = {}

    @classmethod
    def register(cls, connector_cls: type[Connector]) -> type[Connector]:
        source_type = connector_cls.capabilities.source_type
        cls._registry[source_type] = connector_cls
        return connector_cls

    @classmethod
    def get(cls, source_type: str) -> type[Connector]:
        if source_type not in cls._registry:
            raise KeyError(f"Unsupported connector type: '{source_type}'")
        return cls._registry[source_type]

    @classmethod
    def list_capabilities(cls) -> list[ConnectorCapabilities]:
        return [c.capabilities for c in cls._registry.values()]


def register_connector(connector_cls: type[Connector]) -> type[Connector]:
    """Class decorator registering a Connector plugin."""
    return ConnectorRegistry.register(connector_cls)
