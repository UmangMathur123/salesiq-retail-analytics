"""Phase 5 tests: Multi-workspace isolation, onboarding wizard, sample M5 option, and real vs simulated inventory."""

import datetime as dt

import pytest


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_phase5_workspace_isolation_and_onboarding_with_real_inventory_fields(client):
    # Register Business A
    reg_a = await client.post(
        "/api/v1/workspaces/register",
        json={
            "business_name": "Alpha Retail Co",
            "admin_email": "owner@alpha.example.com",
            "admin_password": "AlphaPassword123!",
        },
    )
    assert reg_a.status_code == 201, reg_a.text

    # Register Business B
    reg_b = await client.post(
        "/api/v1/workspaces/register",
        json={
            "business_name": "Beta Wholesale",
            "admin_email": "owner@beta.example.com",
            "admin_password": "BetaPassword123!",
        },
    )
    assert reg_b.status_code == 201, reg_b.text

    tok_a = (await _login(client, "owner@alpha.example.com", "AlphaPassword123!"))["access_token"]
    tok_b = (await _login(client, "owner@beta.example.com", "BetaPassword123!"))["access_token"]
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Fresh workspace starts empty (isolated from default M5 workspace)
    cat_a0 = await client.get("/api/v1/catalog", headers=hdr_a)
    assert cat_a0.status_code == 200
    assert len(cat_a0.json()["items"]) == 0

    # Alpha uploads its own 65-day CSV with real stock_on_hand and lead_time_days (no cost)
    start = dt.date(2026, 1, 1)
    lines = ["date,store,sku,units,price,stock_on_hand,lead_time_days"]
    for i in range(65):
        d = (start + dt.timedelta(days=i)).isoformat()
        lines.append(f"{d},ALPHA_MAIN,ALPHA_SKU_1,{14 + (i % 5)},20.00,25,6")
    csv_bytes = "\n".join(lines).encode()

    up = await client.post(
        "/api/v1/uploads",
        files={"file": ("alpha_sales.csv", csv_bytes, "text/csv")},
        headers=hdr_a,
    )
    assert up.status_code == 201, up.text
    up_j = up.json()

    imp = await client.put(
        "/api/v1/mappings",
        json={
            "connection_id": up_j["connection_id"],
            "upload_id": up_j["upload_id"],
            "template_name": "Alpha Daily",
            "mapping": {
                "date": "date",
                "store_id": "store",
                "item_id": "sku",
                "units": "units",
                "price": "price",
                "stock_on_hand": "stock_on_hand",
                "lead_time_days": "lead_time_days",
            },
            "import_now": True,
            "run_forecast": False,
        },
        headers=hdr_a,
    )
    assert imp.status_code == 200, imp.text
    ds_id_a = imp.json()["dataset_id"]

    # Complete onboarding forecast with custom 14-day horizon
    onb = await client.post("/api/v1/onboarding/forecast", json={"horizon": 14}, headers=hdr_a)
    assert onb.status_code == 200, onb.text
    assert onb.json()["horizon"] == 14

    fc_a = await client.get("/api/v1/forecasts?level=item&node_id=ALPHA_MAIN:ALPHA_SKU_1", headers=hdr_a)
    assert fc_a.status_code == 200
    assert len(fc_a.json()["items"]) == 14

    # Check real stock/lead_time vs simulated cost flags
    rec_a = await client.get("/api/v1/inventory/recommendations", headers=hdr_a)
    assert rec_a.status_code == 200
    rec_item = rec_a.json()["items"][0]
    assert rec_item["on_hand"] == 25.0
    assert rec_item["lead_time_days"] == 6
    assert rec_item["stock_is_simulated"] is False
    assert rec_item["lead_time_is_simulated"] is False
    assert rec_item["cost_is_simulated"] is True

    # Beta CANNOT see Alpha's catalog, connections, datasets, forecasts, or recommendations
    assert (await client.get("/api/v1/catalog", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v1/connections", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v1/datasets", headers=hdr_b)).json()["items"] == []
    assert (await client.get(f"/api/v1/datasets/{ds_id_a}/quality-report", headers=hdr_b)).status_code == 404
    assert (await client.get(f"/api/v1/connections/{up_j['connection_id']}/runs", headers=hdr_b)).status_code == 404
    assert (await client.get("/api/v1/forecasts", headers=hdr_b)).json()["items"] == []

    # Beta loads sample M5 dataset into its own workspace without affecting Alpha
    samp_b = await client.post("/api/v1/workspaces/sample-m5", headers=hdr_b)
    assert samp_b.status_code == 200, samp_b.text
    assert samp_b.json()["series_count"] == 12
    assert len((await client.get("/api/v1/catalog", headers=hdr_b)).json()["items"]) == 12
    assert len((await client.get("/api/v1/catalog", headers=hdr_a)).json()["items"]) == 1
