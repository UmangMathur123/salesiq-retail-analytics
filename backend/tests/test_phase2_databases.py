"""Phase 2 tests: PostgreSQL/MySQL/MSSQL connectors, SSRF protection, SQL injection/write guards, credential non-leakage."""

import datetime as dt
import logging
import os

import pytest
from app.connectors.sql_databases import (
    MSSQLConnector,
    MySQLConnector,
    PostgresConnector,
    validate_external_host,
    validate_single_select_sql,
)
from app.core.config import get_settings
from app.core.crypto import decrypt_credentials, encrypt_credentials
from sqlalchemy import create_engine, text


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_ssrf_blocks_private_and_metadata_hosts_when_hosted(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "false")
    monkeypatch.setenv("ALLOWED_DB_HOSTS", "trusted.internal")
    get_settings.cache_clear()

    try:
        for bad in ("127.0.0.1", "localhost", "10.0.0.1", "172.16.0.5", "192.168.1.20", "169.254.169.254"):
            with pytest.raises(ValueError, match="SSRF|private|loopback"):
                validate_external_host(bad)

        # Explicitly allow-listed host passes
        validate_external_host("trusted.internal")
        # Public IP passes
        validate_external_host("8.8.8.8")
    finally:
        monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")
        monkeypatch.delenv("ALLOWED_DB_HOSTS", raising=False)
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DROP TABLE daily_sales",
        "DELETE FROM daily_sales WHERE 1=1",
        "INSERT INTO users VALUES ('x')",
        "UPDATE items SET cost = 0",
        "SELECT * FROM sales; DROP TABLE users;",
        "SELECT * FROM sales -- comment\n; DELETE FROM sales",
        "SELECT * FROM sales INTO OUTFILE '/tmp/x.csv'",
        "EXEC sp_configure 'xp_cmdshell', 1",
    ],
)
def test_single_select_guard_rejects_write_and_sqli_attempts(bad_sql: str):
    with pytest.raises(ValueError):
        validate_single_select_sql(bad_sql)


def test_single_select_guard_allows_cte_and_clean_select():
    q = validate_single_select_sql("WITH s AS (SELECT * FROM orders) SELECT * FROM s;")
    assert q.startswith("WITH s")


def test_sql_connector_schema_discovery_incremental_fetch_and_write_warning(tmp_path, monkeypatch):
    db_path = tmp_path / "source_pos.db"
    src_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    with src_engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE pos_orders (order_date TEXT, store_code TEXT, sku TEXT, qty REAL, unit_price REAL)")
        )
        start = dt.date(2026, 1, 1)
        for i in range(60):
            d = (start + dt.timedelta(days=i)).isoformat()
            conn.execute(
                text("INSERT INTO pos_orders VALUES (:d, 'ST_1', 'SKU_100', :q, 9.99)"),
                {"d": d, "q": float(12 + (i % 6))},
            )

    pg = PostgresConnector(
        config={
            "host": "db.example.com",
            "port": 5432,
            "database": "pos",
            "table_name": "pos_orders",
            "cursor_field": "order_date",
        },
        credentials={"username": "ro_user", "password": "SuperSecretDBPassword123!"},
    )
    monkeypatch.setattr(pg, "_build_engine", lambda: create_engine(f"sqlite:///{db_path.as_posix()}"))
    monkeypatch.setattr(
        pg,
        "_check_write_permissions",
        lambda _eng: ["Warning: This PostgreSQL user has write permissions."],
    )

    test_res = pg.test_connection()
    assert test_res.ok is True
    assert any("write permissions" in w for w in test_res.warnings)

    schema_res = pg.discover_schema()
    assert any(e["name"] == "pos_orders" for e in schema_res.entities)
    assert schema_res.suggested_mapping["date"] == "order_date"
    assert len(schema_res.sample_rows) == 20

    full_fetch = pg.fetch()
    assert len(full_fetch.sales_df) == 60
    assert full_fetch.next_cursor == "2026-03-01"

    inc_fetch = pg.fetch(since="2026-02-20")
    assert len(inc_fetch.sales_df) == 9
    assert inc_fetch.sales_df["order_date"].min() > "2026-02-20"


def test_credential_encryption_roundtrip_and_connector_classes():
    secret_payload = {"username": "ro_user", "password": "VerySecretPassword!99"}
    token = encrypt_credentials(secret_payload)
    assert "VerySecretPassword" not in token
    assert decrypt_credentials(token) == secret_payload
    assert MySQLConnector.capabilities.source_type == "mysql"
    assert MSSQLConnector.capabilities.source_type == "mssql"


@pytest.mark.asyncio
async def test_credentials_never_leaked_in_api_or_logs(client, caplog):
    caplog.set_level(logging.INFO)
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}
    secret_pwd = "DoNotLeakThisDBSecret_98765"

    create_resp = await client.post(
        "/api/v1/connections",
        json={
            "name": "Warehouse Postgres",
            "connector_type": "postgres",
            "config": {"host": "8.8.8.8", "port": 5432, "database": "sales", "table_name": "orders"},
            "credentials": {"username": "readonly_bi", "password": secret_pwd},
            "schedule_mode": "daily",
        },
        headers=headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    assert secret_pwd not in create_resp.text
    assert create_resp.json()["has_credentials"] is True

    list_resp = await client.get("/api/v1/connections", headers=headers)
    assert list_resp.status_code == 200
    assert secret_pwd not in list_resp.text
    assert secret_pwd not in caplog.text


@pytest.mark.skipif(
    os.getenv("SSIP_RUN_DOCKER_DB_TESTS") != "1",
    reason="Set SSIP_RUN_DOCKER_DB_TESTS=1 with Docker Postgres/MySQL running to execute live container tests.",
)
def test_live_docker_postgres_and_mysql_connectors():
    pg_url = os.getenv("TEST_POSTGRES_CONN_HOST", "127.0.0.1")
    pg = PostgresConnector(
        config={"host": pg_url, "port": 5432, "database": "ssip", "table_name": "daily_sales"},
        credentials={"username": "ssip", "password": "ssip_dev_password"},
    )
    assert pg.test_connection().ok is True

    my_host = os.getenv("TEST_MYSQL_CONN_HOST", "127.0.0.1")
    my = MySQLConnector(
        config={"host": my_host, "port": 3306, "database": "sales_test", "table_name": "orders"},
        credentials={"username": "ro_user", "password": "ro_password"},
    )
    assert my.test_connection().ok is True
