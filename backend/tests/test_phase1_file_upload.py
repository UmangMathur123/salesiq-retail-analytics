"""Phase 1 tests: CSV/XLSX upload, malformed files, wide-to-long, mapping templates, quality report, versioning."""

import datetime as dt
import io

import openpyxl
import pytest


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _make_xlsx_bytes(rows: list[list]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_phase1_csv_and_xlsx_upload_preview_mapping_and_versioning(client):
    viewer = await _login(client, "viewer@ssip.example.com", "ViewerPass123!")
    v_headers = {"Authorization": f"Bearer {viewer['access_token']}"}
    assert (
        await client.post(
            "/api/v1/uploads",
            files={"file": ("test.csv", b"date,sku,qty\n2026-01-01,A,5\n", "text/csv")},
            headers=v_headers,
        )
    ).status_code == 403

    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    # Build a 65-day semicolon-delimited CSV with a PII column and path-traversal filename
    start = dt.date(2026, 1, 1)
    lines = ["txn_date;branch;product_id;sold_qty;unit_price;customer_email;stock_on_hand;lead_time_days"]
    for i in range(65):
        d = (start + dt.timedelta(days=i)).strftime("%d/%m/%Y")
        lines.append(f"{d};SHOP_A;WIDGET_1;{10 + (i % 7)};12.50;buyer@example.com;35;4")
    csv_bytes = "\n".join(lines).encode("utf-8")

    up_resp = await client.post(
        "/api/v1/uploads",
        files={"file": ("../../evil_path/sales_export.csv", csv_bytes, "text/csv")},
        headers=headers,
    )
    assert up_resp.status_code == 201, up_resp.text
    up = up_resp.json()
    assert up["detected_delimiter"] == ";"
    assert up["detected_date_format"] == "%d/%m/%Y"
    assert len(up["preview"]) == 20
    assert up["filename"] == "sales_export.csv"
    assert up["suggested_mapping"]["date"] == "txn_date"
    assert up["suggested_mapping"]["item_id"] == "product_id"
    assert up["suggested_mapping"]["units"] == "sold_qty"

    prev_resp = await client.get(f"/api/v1/uploads/{up['upload_id']}/preview", headers=headers)
    assert prev_resp.status_code == 200
    assert prev_resp.json()["row_count"] == 65

    # Map and import v1
    map_payload = {
        "connection_id": up["connection_id"],
        "upload_id": up["upload_id"],
        "template_name": "POS Semicolon Export",
        "connector_type": "file_upload",
        "mapping": {
            "date": "txn_date",
            "store_id": "branch",
            "item_id": "product_id",
            "units": "sold_qty",
            "price": "unit_price",
            "stock_on_hand": "stock_on_hand",
            "lead_time_days": "lead_time_days",
        },
        "date_format": "%d/%m/%Y",
        "wide_format": False,
        "save_as_template": True,
        "import_now": True,
        "run_forecast": False,
    }
    m1 = await client.put("/api/v1/mappings", json=map_payload, headers=headers)
    assert m1.status_code == 200, m1.text
    assert m1.json()["version_num"] == 1
    assert "customer_email" in m1.json()["quality_report"]["ignored_pii_columns"]
    assert m1.json()["verdict"] in ("Ready", "Ready with warnings")

    # Upload Excel (.xlsx) and verify re-upload creates version 2 (never overwrites)
    xlsx_rows = [["date", "store", "sku", "units"]] + [
        [(start + dt.timedelta(days=i)).isoformat(), "SHOP_A", "WIDGET_2", 8 + (i % 5)] for i in range(60)
    ]
    xlsx_resp = await client.post(
        "/api/v1/uploads",
        files={
            "file": (
                "march.xlsx",
                _make_xlsx_bytes(xlsx_rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=headers,
    )
    assert xlsx_resp.status_code == 201, xlsx_resp.text
    xup = xlsx_resp.json()
    m2 = await client.put(
        "/api/v1/mappings",
        json={
            "connection_id": xup["connection_id"],
            "upload_id": xup["upload_id"],
            "template_name": "Excel Daily",
            "mapping": {"date": "date", "store_id": "store", "item_id": "sku", "units": "units"},
            "import_now": True,
        },
        headers=headers,
    )
    assert m2.status_code == 200
    assert m2.json()["version_num"] == 2

    qr = await client.get(f"/api/v1/datasets/{m2.json()['dataset_id']}/quality-report", headers=headers)
    assert qr.status_code == 200
    assert qr.json()["quality_report"]["row_count"] == 60


@pytest.mark.asyncio
async def test_phase1_wide_format_and_malformed_file_rejections(client):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    # Reject binary / executable / fake xlsx
    bad_ext = await client.post(
        "/api/v1/uploads",
        files={"file": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")},
        headers=headers,
    )
    assert bad_ext.status_code == 400

    fake_xlsx = await client.post(
        "/api/v1/uploads",
        files={"file": ("fake.xlsx", b"not-a-zip-file", "application/octet-stream")},
        headers=headers,
    )
    assert fake_xlsx.status_code == 400

    binary_csv = await client.post(
        "/api/v1/uploads",
        files={"file": ("corrupt.csv", b"a,b\x00c,d\n", "text/csv")},
        headers=headers,
    )
    assert binary_csv.status_code == 400

    # Wide-format CSV (one column per date)
    start = dt.date(2026, 2, 1)
    date_cols = [(start + dt.timedelta(days=i)).isoformat() for i in range(35)]
    header = "store_id,item_id," + ",".join(date_cols)
    row1 = "WIDE_ST,WIDE_SKU_1," + ",".join(str(5 + (i % 4)) for i in range(35))
    wide_bytes = f"{header}\n{row1}\n".encode()

    up_w = await client.post(
        "/api/v1/uploads",
        files={"file": ("wide_sales.csv", wide_bytes, "text/csv")},
        headers=headers,
    )
    assert up_w.status_code == 201
    assert up_w.json()["is_wide_format"] is True

    m_w = await client.put(
        "/api/v1/mappings",
        json={
            "connection_id": up_w.json()["connection_id"],
            "upload_id": up_w.json()["upload_id"],
            "template_name": "Wide Matrix",
            "mapping": {"store_id": "store_id", "item_id": "item_id"},
            "wide_format": True,
            "import_now": True,
        },
        headers=headers,
    )
    assert m_w.status_code == 200
    assert m_w.json()["verdict"] == "Ready with warnings"  # 35 days < 56 recommended

    # Too short history (< 14 days) -> "Not enough data"
    short_csv = "date,store,sku,units\n" + "\n".join(
        f"{(start + dt.timedelta(days=i)).isoformat()},S1,SKU1,4" for i in range(5)
    )
    up_short = await client.post(
        "/api/v1/uploads",
        files={"file": ("short.csv", short_csv.encode("utf-8"), "text/csv")},
        headers=headers,
    )
    assert up_short.status_code == 201
    m_short = await client.put(
        "/api/v1/mappings",
        json={
            "connection_id": up_short.json()["connection_id"],
            "upload_id": up_short.json()["upload_id"],
            "template_name": "Too Short",
            "mapping": {"date": "date", "store_id": "store", "item_id": "sku", "units": "units"},
            "import_now": True,
        },
        headers=headers,
    )
    assert m_short.status_code == 400
    assert "Not enough data" in m_short.json()["message"] or "14 days" in m_short.json()["message"]
