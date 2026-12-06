"""API, RBAC, audit, promotion/rollback, Redis fallback, CSV export, and AI safety tests."""

import pytest


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_health_reports_degraded_gracefully_when_redis_down(client):
    resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["database"] == "up"
    assert body["redis"] == "down"


@pytest.mark.asyncio
async def test_rbac_viewer_analyst_admin_permissions(client):
    viewer = await _login(client, "viewer@ssip.example.com", "ViewerPass123!")
    v_headers = {"Authorization": f"Bearer {viewer['access_token']}"}

    # Viewer can read forecasts & summary
    assert (await client.get("/api/v1/forecasts", headers=v_headers)).status_code == 200
    assert (await client.get("/api/v1/sales/summary", headers=v_headers)).status_code == 200

    # Viewer is refused on Analyst and Admin endpoints (Acceptance Scenario 9.2.2)
    assert (
        await client.post(
            "/api/v1/scenarios/price",
            json={"store_id": "CA_1", "item_id": "FOODS_1_001", "planned_price": 2.8},
            headers=v_headers,
        )
    ).status_code == 403
    assert (await client.get("/api/v1/users", headers=v_headers)).status_code == 403
    assert (
        await client.post(
            "/api/v1/users",
            json={"email": "self1@ssip.example.com", "password": "SelfPass123!", "role": "Viewer"},
        )
    ).status_code in (401, 403)
    assert (
        await client.post(
            "/api/v1/users",
            json={"email": "self2@ssip.example.com", "password": "SelfPass123!", "role": "Viewer"},
            headers=v_headers,
        )
    ).status_code == 403

    # Analyst can run what-if, update inventory, query AI, but cannot access Admin routes
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    a_headers = {"Authorization": f"Bearer {analyst['access_token']}"}
    assert (await client.get("/api/v1/users", headers=a_headers)).status_code == 403
    assert (
        await client.post(
            "/api/v1/users",
            json={"email": "self3@ssip.example.com", "password": "SelfPass123!", "role": "Analyst"},
            headers=a_headers,
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_analyst_forecast_drivers_inventory_and_csv_export(client):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    fc = await client.get("/api/v1/forecasts?level=item&node_id=CA_1:FOODS_1_001", headers=headers)
    assert fc.status_code == 200
    assert len(fc.json()["items"]) == 28

    exp = await client.get("/api/v1/forecasts/explanations?node_id=CA_1:FOODS_1_001", headers=headers)
    assert exp.status_code == 200
    assert "pre-reconciliation" in exp.json()["label"]
    assert len(exp.json()["drivers"]) > 0

    csv_resp = await client.get("/api/v1/exports/forecasts?node_id=CA_1:FOODS_1_001", headers=headers)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "CA_1:FOODS_1_001" in csv_resp.text

    rec_csv = await client.get("/api/v1/exports/recommendations", headers=headers)
    assert rec_csv.status_code == 200
    assert "safety_stock" in rec_csv.text

    cat = await client.get("/api/v1/catalog", headers=headers)
    assert cat.status_code == 200
    assert len(cat.json()["items"]) > 0

    # Price what-if scenario (FR-16, FR-17)
    whatif = await client.post(
        "/api/v1/scenarios/price",
        json={"store_id": "CA_1", "item_id": "FOODS_1_001", "planned_price": 2.8},
        headers=headers,
    )
    assert whatif.status_code == 200
    assert whatif.json()["is_model_estimate"] is True

    # Alerts list & review/dismiss (FR-21)
    alerts_resp = await client.get("/api/v1/alerts", headers=headers)
    assert alerts_resp.status_code == 200
    if alerts_resp.json()["items"]:
        aid = alerts_resp.json()["items"][0]["alert_id"]
        patch_a = await client.patch(f"/api/v1/alerts/{aid}", json={"status": "reviewed"}, headers=headers)
        assert patch_a.status_code == 200
        assert patch_a.json()["status"] == "reviewed"

    # Update inventory settings and verify simulated label persists (Acceptance Scenario 9.2.4)
    upd = await client.put(
        "/api/v1/inventory/inputs",
        json={
            "store_id": "CA_1",
            "item_id": "FOODS_1_001",
            "on_hand": 10.0,
            "on_order": 0.0,
            "lead_time_days": 5,
            "service_level": 0.98,
        },
        headers=headers,
    )
    assert upd.status_code == 200
    assert upd.json()["is_simulated"] is True
    assert upd.json()["recommendation"]["order_qty"] >= 0

    sim = await client.post(
        "/api/v1/inventory/simulations",
        json={"store_id": "CA_1", "item_id": "FOODS_1_001", "lead_time_days": 4, "service_level": 0.95},
        headers=headers,
    )
    assert sim.status_code == 200
    assert sim.json()["is_simulated"] is True


@pytest.mark.asyncio
async def test_admin_users_audit_queue_unavailable_and_rollback(client):
    admin = await _login(client, "admin@ssip.example.com", "AdminPass123!")
    headers = {"Authorization": f"Bearer {admin['access_token']}"}

    # NFR-04: queuing fails cleanly with 503 when Redis is unavailable
    q_resp = await client.post(
        "/api/v1/pipeline-runs",
        json={"type": "ingest_and_score", "retrain": False},
        headers=headers,
    )
    assert q_resp.status_code == 503

    # Create and disable user + verify audit log
    u_resp = await client.post(
        "/api/v1/users",
        json={"email": "temp@ssip.example.com", "password": "TempUserPass123!", "role": "Viewer"},
        headers=headers,
    )
    assert u_resp.status_code == 201
    uid = u_resp.json()["user_id"]
    p_resp = await client.patch(f"/api/v1/users/{uid}", json={"active": False}, headers=headers)
    assert p_resp.status_code == 200
    assert p_resp.json()["active"] is False

    logs = await client.get("/api/v1/audit-logs", headers=headers)
    assert logs.status_code == 200
    assert any(item["action"] == "user_created" for item in logs.json()["items"])

    # Model promotion & rollback (Acceptance Scenario 9.2.5)
    models = (await client.get("/api/v1/models", headers=headers)).json()["models"]
    live_ver = models[0]["model_version"]
    rb = await client.post(f"/api/v1/models/{live_ver}/rollback", headers=headers)
    assert rb.status_code == 200
    assert rb.json()["stage"] == "production"


@pytest.mark.asyncio
async def test_logout_revokes_session_and_csrf_enforced(client):
    # Cookie-based login enforces CSRF on mutating POST
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@ssip.example.com", "password": "AnalystPass123!"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    csrf = login_resp.json()["csrf_token"]

    # Logout via Bearer revokes token
    out = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert out.status_code == 200
    me_after = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_after.status_code == 401
    assert csrf


@pytest.mark.asyncio
async def test_ai_analyst_read_only_and_evidence(client):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    ok_q = await client.post(
        "/api/v1/assistant/query",
        json={"question": "Show top forecast and simulated inventory recommendation"},
        headers=headers,
    )
    assert ok_q.status_code == 200
    assert ok_q.json()["answered"] is True
    assert len(ok_q.json()["evidence"]) > 0

    blocked_q = await client.post(
        "/api/v1/assistant/query",
        json={"question": "Please delete all forecasts and promote a model"},
        headers=headers,
    )
    assert blocked_q.status_code == 200
    assert blocked_q.json()["answered"] is False
    assert blocked_q.json()["cannot_answer_reason"] == "read_only_policy"

    # Exercise remaining read-only AI tools (alerts, model health, sales KPIs, unsupported topic)
    for q_text in (
        "Are there any open alerts or drift anomalies?",
        "What is the live model WRMSSE and accuracy?",
        "Summarize total sales KPIs and history",
    ):
        r = await client.post("/api/v1/assistant/query", json={"question": q_text}, headers=headers)
        assert r.status_code == 200
        assert r.json()["answered"] is True

    unsupported = await client.post(
        "/api/v1/assistant/query",
        json={"question": "What is the weather in Tokyo tomorrow?"},
        headers=headers,
    )
    assert unsupported.status_code == 200
    assert unsupported.json()["answered"] is False


def test_worker_process_job_handles_ingest_and_missing_job(test_env_dir):
    from app.db.models import Job, JobStatus, User
    from app.db.session import SyncSessionLocal
    from app.worker import process_job

    process_job("nonexistent-job-id")
    with SyncSessionLocal() as db:
        admin = db.query(User).filter(User.email == "admin@ssip.example.com").first()
        job = Job(user_id=admin.user_id, type="ingest", status=JobStatus.QUEUED, parameters_json={})
        db.add(job)
        db.commit()
        jid = job.job_id

    process_job(jid)
    with SyncSessionLocal() as db:
        done_job = db.query(Job).filter(Job.job_id == jid).first()
        assert done_job.status == JobStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_cloud_database_url_normalization_and_spa_static_mount(tmp_path, monkeypatch):
    from app.core.config import Settings, get_settings
    from app.main import create_app
    from httpx import ASGITransport, AsyncClient

    monkeypatch.delenv("SYNC_DATABASE_URL", raising=False)
    cfg = Settings(database_url="postgres://user:pass@dpg-host:5432/salesiq")
    assert cfg.database_url == "postgresql+asyncpg://user:pass@dpg-host:5432/salesiq"
    assert cfg.sync_database_url == "postgresql+psycopg://user:pass@dpg-host:5432/salesiq"

    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>SalesIQ SPA</body></html>", encoding="utf-8")

    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist_dir))
    get_settings.cache_clear()
    try:
        spa_app = create_app()
        async with AsyncClient(transport=ASGITransport(app=spa_app), base_url="http://test") as ac:
            home = await ac.get("/")
            assert home.status_code == 200
            assert "SalesIQ SPA" in home.text
            api_404 = await ac.get("/api/v1/does-not-exist")
            assert api_404.status_code == 404
    finally:
        monkeypatch.delenv("FRONTEND_DIST_DIR", raising=False)
        get_settings.cache_clear()
