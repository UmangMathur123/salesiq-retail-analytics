"""Phase 4 tests: API-key ingest, per-row validation, late-record updates, HMAC webhooks, Prefect sync & alerts."""

import datetime as dt
import hashlib
import hmac
import json

import pytest
from app.connectors.sql_databases import PostgresConnector
from app.core.crypto import decrypt_credentials
from app.db.models import Alert, DailySale, DataConnection
from app.db.session import SyncSessionLocal
from app.pipeline.sync_flows import (
    REPEATED_FAILURE_THRESHOLD,
    run_scheduled_sync_sweep,
    scheduled_sync_sweep_flow,
)


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_phase4_api_key_ingest_per_row_errors_and_late_record_reversioning(client):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    # Missing API key rejected
    no_key = await client.post(
        "/api/v1/ingest/sales",
        json={"records": [{"date": "2026-04-01", "store_id": "S1", "item_id": "SKU1", "units": 5}]},
    )
    assert no_key.status_code == 401

    key_resp = await client.post("/api/v1/api-keys", json={"name": "POS Nightly Push"}, headers=headers)
    assert key_resp.status_code == 201
    raw_key = key_resp.json()["api_key"]
    key_id = key_resp.json()["key_id"]

    # Mixed valid + invalid rows -> partial success with per-row error report
    batch = {
        "records": [
            {"date": "2026-04-01", "store_id": "LIVE_ST", "item_id": "LIVE_SKU", "units": 10, "price": 5.0},
            {"date": "bad-date", "store_id": "LIVE_ST", "item_id": "LIVE_SKU", "units": 5},
            {"date": "2026-04-02", "store_id": "LIVE_ST", "item_id": "LIVE_SKU", "units": -3},
        ]
    }
    ing1 = await client.post("/api/v1/ingest/sales", json=batch, headers={"X-API-Key": raw_key})
    assert ing1.status_code == 200, ing1.text
    b1 = ing1.json()
    assert b1["status"] == "partial"
    assert b1["rows_accepted"] == 1
    assert b1["rows_rejected"] == 2
    assert len(b1["errors"]) == 2
    v1 = b1["version_num"]

    # Late/corrected record for 2026-04-01 -> idempotent update (rows_updated == 1, new version)
    ing2 = await client.post(
        "/api/v1/ingest/sales",
        json={
            "records": [{"date": "2026-04-01", "store_id": "LIVE_ST", "item_id": "LIVE_SKU", "units": 18, "price": 5.0}]
        },
        headers={"X-API-Key": raw_key},
    )
    assert ing2.status_code == 200
    assert ing2.json()["rows_updated"] == 1
    assert ing2.json()["version_num"] == v1 + 1

    with SyncSessionLocal() as db:
        matches = (
            db.query(DailySale)
            .filter(
                DailySale.workspace_id == "default",
                DailySale.store_id == "LIVE_ST",
                DailySale.item_id == "LIVE_SKU",
                DailySale.date == dt.date(2026, 4, 1),
            )
            .all()
        )
        assert len(matches) == 1
        assert matches[0].units == 18.0

    # Revoke key blocks future ingest
    rev = await client.delete(f"/api/v1/api-keys/{key_id}", headers=headers)
    assert rev.status_code == 200
    after_rev = await client.post(
        "/api/v1/ingest/sales",
        json={"records": [{"date": "2026-04-03", "store_id": "LIVE_ST", "item_id": "LIVE_SKU", "units": 4}]},
        headers={"X-API-Key": raw_key},
    )
    assert after_rev.status_code == 401


@pytest.mark.asyncio
async def test_phase4_hmac_webhook_and_prefect_repeated_failure_alerts(client, monkeypatch):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    conn_resp = await client.post(
        "/api/v1/connections",
        json={
            "name": "Shopify Live Webhook",
            "connector_type": "webhook_push",
            "config": {},
            "credentials": {"webhook_secret": "whsec_test_secret_123"},
            "schedule_mode": "manual",
        },
        headers=headers,
    )
    assert conn_resp.status_code == 201
    cid = conn_resp.json()["connection_id"]
    assert "whsec_test_secret_123" not in conn_resp.text

    payload_bytes = json.dumps(
        {"records": [{"date": "2026-04-05", "store_id": "WH_ST", "item_id": "WH_SKU", "units": 7}]}
    ).encode()

    # Invalid signature rejected
    bad_wh = await client.post(
        f"/api/v1/webhooks/{cid}",
        content=payload_bytes,
        headers={"X-SalesIQ-Signature": "sha256=deadbeef", "Content-Type": "application/json"},
    )
    assert bad_wh.status_code == 401

    # Valid HMAC signature accepted
    with SyncSessionLocal() as db:
        c_row = db.query(DataConnection).filter(DataConnection.connection_id == cid).one()
        secret = decrypt_credentials(c_row.webhook_secret_enc)["secret"]
    sig = "sha256=" + hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()
    ok_wh = await client.post(
        f"/api/v1/webhooks/{cid}",
        content=payload_bytes,
        headers={"X-SalesIQ-Signature": sig, "Content-Type": "application/json"},
    )
    assert ok_wh.status_code == 200, ok_wh.text
    assert ok_wh.json()["rows_accepted"] == 1

    # Prefect scheduled sweep with failing hourly connection raises in-app alert after 3 failures
    bad_conn = await client.post(
        "/api/v1/connections",
        json={
            "name": "Broken Hourly DB",
            "connector_type": "postgres",
            "config": {"host": "nonexistent.invalid", "port": 5432, "database": "db", "table_name": "t"},
            "credentials": {"username": "u", "password": "p"},
            "schedule_mode": "hourly",
        },
        headers=headers,
    )
    assert bad_conn.status_code == 201
    bad_cid = bad_conn.json()["connection_id"]

    assert hasattr(scheduled_sync_sweep_flow, "fn")

    def _fail_fetch(self, since=None):
        raise RuntimeError("Connection refused")

    monkeypatch.setattr(PostgresConnector, "fetch", _fail_fetch)

    for _ in range(REPEATED_FAILURE_THRESHOLD):
        with SyncSessionLocal() as db:
            row = db.query(DataConnection).filter(DataConnection.connection_id == bad_cid).one()
            row.next_run_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)
            db.commit()
        run_scheduled_sync_sweep(use_prefect_tasks=False)

    with SyncSessionLocal() as db:
        alerts = db.query(Alert).filter(Alert.type == "sync_failure", Alert.entity == "Broken Hourly DB").all()
        assert len(alerts) >= 1
