"""Phase 2 Database Connectors (PostgreSQL, MySQL/MariaDB, SQL Server) with SSRF, read-only & SQL guards."""

import ipaddress
import re
import socket
from typing import Any

import pandas as pd
import pytds
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine

from app.connectors.base import (
    ConnectionTestResult,
    Connector,
    ConnectorCapabilities,
    FetchResult,
    SchemaDiscoveryResult,
)
from app.connectors.canonical import suggest_column_mapping
from app.connectors.registry import register_connector
from app.core.config import get_settings

FORBIDDEN_SQL_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|replace|grant|revoke|"
    r"merge|call|exec|execute|copy|load\s+data|into\s+outfile|into\s+dumpfile|attach|detach|pragma)\b",
    re.IGNORECASE,
)

IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")


def validate_external_host(host: str) -> None:
    """Block internal/private network addresses (SSRF protection) unless explicitly allowed."""
    settings = get_settings()
    clean_host = (host or "").strip().lower()
    if not clean_host:
        raise ValueError("Database host is required.")

    if settings.allow_private_db_hosts or clean_host in settings.allowed_db_hosts_list:
        return

    if clean_host in ("localhost", "localhost.localdomain"):
        raise ValueError(
            "SSRF protection blocked private/loopback host 'localhost'. "
            "Add it to ALLOWED_DB_HOSTS for self-hosted installs."
        )

    def _check_ip(ip_str: str) -> None:
        ip = ipaddress.ip_address(ip_str)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError(
                f"SSRF protection blocked internal/private IP address '{ip_str}'. "
                "Add the host to ALLOWED_DB_HOSTS for self-hosted installs."
            )

    try:
        _check_ip(clean_host)
        return
    except ValueError as exc:
        if "SSRF" in str(exc):
            raise

    try:
        infos = socket.getaddrinfo(clean_host, None)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve database host '{clean_host}'.") from exc

    for info in infos:
        _check_ip(info[4][0])


def validate_single_select_sql(sql_query: str) -> str:
    """Allow strictly one read-only SELECT (or CTE WITH ... SELECT) statement."""
    if not sql_query or not sql_query.strip():
        raise ValueError("SQL query cannot be empty.")

    # Strip SQL line and block comments before checking statement structure
    no_comments = re.sub(r"--[^\n]*", " ", sql_query)
    no_comments = re.sub(r"/\*.*?\*/", " ", no_comments, flags=re.DOTALL).strip()

    # Allow at most one trailing semicolon
    if no_comments.endswith(";"):
        no_comments = no_comments[:-1].strip()

    if ";" in no_comments:
        raise ValueError("Only a single SELECT statement is allowed (multiple statements rejected).")

    if not re.match(r"^(select|with)\b", no_comments, re.IGNORECASE):
        raise ValueError("Only a single read-only SELECT query is allowed.")

    if FORBIDDEN_SQL_KEYWORDS.search(no_comments):
        raise ValueError("Write or administrative SQL keywords are not permitted in read-only queries.")

    return no_comments


class _BaseSQLConnector(Connector):
    """Shared SQLAlchemy-based table/view discovery, read-only check, and parameterised fetch."""

    dialect_name: str = ""

    def _build_engine(self) -> Engine:
        host = str(self.config.get("host", "")).strip()
        validate_external_host(host)
        port = int(self.config.get("port", self._default_port()))
        database = str(self.config.get("database", "")).strip()
        username = str(self.credentials.get("username") or self.config.get("username") or "").strip()
        password = str(self.credentials.get("password") or "")
        ssl_mode = str(self.config.get("ssl_mode", "prefer")).lower()

        if self.dialect_name == "postgresql":
            connect_args: dict[str, Any] = {"connect_timeout": 10}
            if ssl_mode in ("require", "verify-ca", "verify-full"):
                connect_args["sslmode"] = ssl_mode
            url = URL.create(
                "postgresql+psycopg",
                username=username,
                password=password,
                host=host,
                port=port,
                database=database,
            )
            return create_engine(url, connect_args=connect_args, pool_pre_ping=True)

        if self.dialect_name == "mysql":
            connect_args = {"connect_timeout": 10, "read_timeout": get_settings().db_query_timeout_seconds}
            if ssl_mode == "require":
                connect_args["ssl"] = {"ssl_mode": "REQUIRED"}
            url = URL.create(
                "mysql+pymysql",
                username=username,
                password=password,
                host=host,
                port=port,
                database=database,
            )
            return create_engine(url, connect_args=connect_args, pool_pre_ping=True)

        if self.dialect_name == "mssql":
            # Pure-Python python-tds connection via SQLAlchemy creator
            def _creator():
                return pytds.connect(
                    server=host,
                    port=port,
                    database=database,
                    user=username,
                    password=password,
                    timeout=get_settings().db_query_timeout_seconds,
                    login_timeout=10,
                )

            return create_engine("mssql+pytds://", creator=_creator, pool_pre_ping=True)

        raise ValueError(f"Unsupported SQL dialect '{self.dialect_name}'.")

    def _default_port(self) -> int:
        return {"postgresql": 5432, "mysql": 3306, "mssql": 1433}.get(self.dialect_name, 5432)

    def _check_write_permissions(self, engine: Engine) -> list[str]:
        """Warn if the configured database user appears to hold write permissions."""
        warnings: list[str] = []
        try:
            with engine.connect() as conn:
                if self.dialect_name == "postgresql":
                    row = conn.execute(
                        text(
                            "SELECT has_database_privilege(current_user, current_database(), 'CREATE'), "
                            "EXISTS (SELECT 1 FROM information_schema.table_privileges "
                            "WHERE grantee = current_user AND privilege_type IN ('INSERT','UPDATE','DELETE'))"
                        )
                    ).first()
                    if row and (row[0] or row[1]):
                        warnings.append(
                            "Warning: This PostgreSQL user has write permissions. "
                            "SalesIQ strongly recommends using a dedicated READ-ONLY database user."
                        )
                elif self.dialect_name == "mysql":
                    grants = [str(r[0]).upper() for r in conn.execute(text("SHOW GRANTS FOR CURRENT_USER()")).all()]
                    joined = " ".join(grants)
                    if any(tok in joined for tok in ("ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE")):
                        warnings.append(
                            "Warning: This MySQL user has write permissions. "
                            "SalesIQ strongly recommends using a dedicated READ-ONLY database user."
                        )
                elif self.dialect_name == "mssql":
                    perms = conn.execute(
                        text(
                            "SELECT permission_name FROM fn_my_permissions(NULL, 'DATABASE') "
                            "WHERE permission_name IN ('INSERT','UPDATE','DELETE','ALTER')"
                        )
                    ).all()
                    if perms:
                        warnings.append(
                            "Warning: This SQL Server user has write permissions. "
                            "SalesIQ strongly recommends using a dedicated READ-ONLY database user."
                        )
        except Exception:  # noqa: BLE001
            warnings.append(
                "Could not verify read-only grants automatically; please confirm the database user is READ-ONLY."
            )
        return warnings

    def test_connection(self) -> ConnectionTestResult:
        if self.config.get("ssh_tunnel", {}).get("enabled"):
            # Validate SSH tunnel host against SSRF too
            ssh_host = self.config["ssh_tunnel"].get("host", "")
            validate_external_host(ssh_host)
        engine = self._build_engine()
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            warnings = self._check_write_permissions(engine)
            return ConnectionTestResult(
                ok=True,
                message="Database connection succeeded.",
                warnings=warnings,
                details={"dialect": self.dialect_name},
            )
        finally:
            engine.dispose()

    def discover_schema(self) -> SchemaDiscoveryResult:
        engine = self._build_engine()
        try:
            insp = inspect(engine)
            entities: list[dict[str, Any]] = []
            for table_name in insp.get_table_names() + insp.get_view_names():
                cols = [{"name": c["name"], "type": str(c["type"])} for c in insp.get_columns(table_name)]
                entities.append({"name": table_name, "columns": cols})

            selected_table = self.config.get("table_name")
            custom_sql = self.config.get("sql_query")
            sample_rows: list[dict[str, Any]] = []
            suggested: dict[str, str] = {}

            if custom_sql:
                clean_sql = validate_single_select_sql(custom_sql)
                with engine.connect() as conn:
                    df = pd.read_sql_query(text(f"SELECT * FROM ({clean_sql}) AS _q LIMIT 20"), conn)
                suggested = suggest_column_mapping([str(c) for c in df.columns])
                sample_rows = df.fillna("").astype(str).to_dict(orient="records")
            elif selected_table:
                if not IDENTIFIER_PATTERN.match(selected_table):
                    raise ValueError("Invalid table or view name.")
                known = {e["name"] for e in entities}
                if selected_table not in known:
                    raise ValueError(f"Table or view '{selected_table}' was not found.")
                with engine.connect() as conn:
                    df = pd.read_sql_query(text(f"SELECT * FROM {selected_table} LIMIT 20"), conn)
                suggested = suggest_column_mapping([str(c) for c in df.columns])
                sample_rows = df.fillna("").astype(str).to_dict(orient="records")
            elif entities:
                suggested = suggest_column_mapping([c["name"] for c in entities[0]["columns"]])

            return SchemaDiscoveryResult(
                entities=entities,
                suggested_mapping=suggested,
                sample_rows=sample_rows,
            )
        finally:
            engine.dispose()

    def fetch(self, since: str | None = None) -> FetchResult:
        settings = get_settings()
        max_rows = settings.db_max_rows
        timeout_sec = settings.db_query_timeout_seconds
        cursor_col = self.config.get("cursor_field")
        custom_sql = self.config.get("sql_query")
        table_name = self.config.get("table_name")

        engine = self._build_engine()
        try:
            insp = inspect(engine)
            params: dict[str, Any] = {}

            if custom_sql:
                base_sql = validate_single_select_sql(custom_sql)
                if since and cursor_col:
                    if not IDENTIFIER_PATTERN.match(cursor_col):
                        raise ValueError("Invalid incremental cursor column name.")
                    query = f"SELECT * FROM ({base_sql}) AS _src WHERE {cursor_col} > :since"
                    params["since"] = since
                else:
                    query = f"SELECT * FROM ({base_sql}) AS _src"
            elif table_name:
                if not IDENTIFIER_PATTERN.match(table_name):
                    raise ValueError("Invalid table or view name.")
                known = set(insp.get_table_names() + insp.get_view_names())
                if table_name not in known:
                    raise ValueError(f"Table or view '{table_name}' does not exist.")
                if since and cursor_col:
                    if not IDENTIFIER_PATTERN.match(cursor_col):
                        raise ValueError("Invalid incremental cursor column name.")
                    query = f"SELECT * FROM {table_name} WHERE {cursor_col} > :since"
                    params["since"] = since
                else:
                    query = f"SELECT * FROM {table_name}"
            else:
                raise ValueError("Specify either a table/view name or a single SELECT query.")

            if self.dialect_name == "mssql":
                wrapped_sql = f"SELECT TOP {int(max_rows)} * FROM ({query}) AS _lim"
            else:
                wrapped_sql = f"{query} LIMIT {int(max_rows)}"

            with engine.connect() as conn:
                if conn.dialect.name == "postgresql":
                    conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_sec * 1000)}"))
                df = pd.read_sql_query(text(wrapped_sql), conn, params=params)

            next_cursor = since
            if cursor_col and cursor_col in df.columns and not df.empty:
                next_cursor = str(df[cursor_col].dropna().max())
            return FetchResult(sales_df=df, next_cursor=next_cursor)
        finally:
            engine.dispose()


@register_connector
class PostgresConnector(_BaseSQLConnector):
    dialect_name = "postgresql"
    capabilities = ConnectorCapabilities(
        source_type="postgres",
        display_name="PostgreSQL",
        group="Databases",
        supports_incremental=True,
        supports_live=False,
        description="Connect to a PostgreSQL database using a read-only user and table or SELECT query.",
    )


@register_connector
class MySQLConnector(_BaseSQLConnector):
    dialect_name = "mysql"
    capabilities = ConnectorCapabilities(
        source_type="mysql",
        display_name="MySQL / MariaDB",
        group="Databases",
        supports_incremental=True,
        supports_live=False,
        description="Connect to MySQL or MariaDB using a read-only user and table or SELECT query.",
    )


@register_connector
class MSSQLConnector(_BaseSQLConnector):
    dialect_name = "mssql"
    capabilities = ConnectorCapabilities(
        source_type="mssql",
        display_name="SQL Server",
        group="Databases",
        supports_incremental=True,
        supports_live=False,
        description="Connect to Microsoft SQL Server using a read-only user and table or SELECT query.",
    )
