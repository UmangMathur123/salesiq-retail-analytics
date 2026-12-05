"""Phase 3 tests: Google Sheets, Shopify, WooCommerce, Tally XML/Agent, and ERP mapping presets."""

import sys
from pathlib import Path

import httpx
import pytest
from app.connectors.business_apps import (
    ERP_PRESET_TEMPLATES,
    GoogleSheetsConnector,
    ShopifyConnector,
    TallyExportConnector,
    WooCommerceConnector,
    parse_google_sheet_link,
    parse_tally_xml_bytes,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "agent"))


async def _login(client, email: str, password: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = "", headers: dict | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.content = text.encode("utf-8") if text else b""
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=None)


def test_parse_google_sheet_link_and_ssrf_guard():
    std = parse_google_sheet_link(
        "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit?gid=987#gid=987"
    )
    assert std["spreadsheet_id"] == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
    assert std["gid"] == "987"

    pub = parse_google_sheet_link(
        "https://docs.google.com/spreadsheets/d/e/2PACX-1vTestPublishedId/pubhtml?gid=0&single=true"
    )
    assert pub["published_id"] == "2PACX-1vTestPublishedId"
    assert pub["gid"] == "0"

    bare = parse_google_sheet_link("sheet123_abc")
    assert bare["spreadsheet_id"] == "sheet123_abc"

    with pytest.raises(ValueError, match="docs.google.com"):
        parse_google_sheet_link("http://127.0.0.1:8000/secret")
    with pytest.raises(ValueError, match="docs.google.com"):
        parse_google_sheet_link("https://evil.example.com/spreadsheets/d/12345678")


def test_google_sheets_link_only_mode_mocked(monkeypatch):
    csv_body = "date,store,sku,units\n2026-01-01,MAIN,SKU_1,10\n2026-01-02,MAIN,SKU_1,14\n"
    seen_urls: list[str] = []

    def fake_get(self, url, **kwargs):
        seen_urls.append(url)
        if "gid=42" in url and "docusercontent" not in url and "googleusercontent" not in url:
            return _FakeResponse(
                302,
                headers={"location": "https://doc-01.googleusercontent.com/export/csv_data"},
            )
        return _FakeResponse(200, text=csv_body, headers={"content-type": "text/csv; charset=utf-8"})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    gs = GoogleSheetsConnector(
        config={
            "spreadsheet_url": "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#gid=42",
            "auth_mode": "public_link",
        },
        credentials={},
    )
    res = gs.test_connection()
    assert res.ok is True
    assert "via link" in res.message
    assert any("export?format=csv&gid=42" in u for u in seen_urls)

    schema = gs.discover_schema()
    assert schema.suggested_mapping["item_id"] == "sku"
    assert len(schema.sample_rows) == 2

    fetched = gs.fetch()
    assert len(fetched.sales_df) == 2
    assert list(fetched.sales_df.columns) == ["date", "store", "sku", "units"]


def test_google_sheets_private_link_returns_clear_error(monkeypatch):
    def fake_get_login_redirect(self, url, **kwargs):
        return _FakeResponse(302, headers={"location": "https://accounts.google.com/ServiceLogin"})

    monkeypatch.setattr(httpx.Client, "get", fake_get_login_redirect)
    gs = GoogleSheetsConnector(
        config={"spreadsheet_url": "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit"},
        credentials={},
    )
    res = gs.test_connection()
    assert res.ok is False
    assert "Anyone with the link" in res.message


def test_google_sheets_oauth_with_full_url(monkeypatch):
    seen_urls: list[str] = []

    def fake_get(self, url, **kwargs):
        seen_urls.append(url)
        return _FakeResponse(200, {"properties": {"title": "URL OAuth Sheet"}})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    gs = GoogleSheetsConnector(
        config={"spreadsheet_url": "https://docs.google.com/spreadsheets/d/mySheetId12345/edit#gid=0"},
        credentials={"access_token": "oauth_ro_token"},
    )
    res = gs.test_connection()
    assert res.ok is True
    assert any("/v4/spreadsheets/mySheetId12345" in u for u in seen_urls)


def test_google_sheets_connector_mocked(monkeypatch):
    def fake_get(self, url, **kwargs):
        if "values/" in url:
            return _FakeResponse(
                200,
                {
                    "values": [
                        ["date", "store", "sku", "units"],
                        ["2026-01-01", "MAIN", "SKU_1", "10"],
                        ["2026-01-02", "MAIN", "SKU_1", "14"],
                    ]
                },
            )
        return _FakeResponse(200, {"properties": {"title": "Daily Store Sales"}})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    gs = GoogleSheetsConnector(
        config={"spreadsheet_id": "sheet123", "sheet_range": "Sheet1!A1:D100"},
        credentials={"access_token": "oauth_ro_token"},
    )
    t = gs.test_connection()
    assert t.ok is True
    assert "Daily Store Sales" in t.message
    res = gs.fetch()
    assert len(res.sales_df) == 2
    assert list(res.sales_df.columns) == ["date", "store", "sku", "units"]


def test_shopify_and_woocommerce_connectors_mocked(monkeypatch):
    def fake_get(self, url, **kwargs):
        if "shop.json" in url:
            return _FakeResponse(200, {"shop": {"name": "Urban Mart"}})
        if "orders.json" in url:
            return _FakeResponse(
                200,
                {
                    "orders": [
                        {
                            "created_at": "2026-03-01T10:00:00Z",
                            "updated_at": "2026-03-01T11:00:00Z",
                            "cancelled_at": None,
                            "location_id": "LOC_1",
                            "customer": {"email": "secret@buyer.com"},
                            "line_items": [{"sku": "TEE-BLK-M", "title": "Black Tee", "quantity": 3, "price": "19.99"}],
                        },
                        {
                            "created_at": "2026-03-01T12:00:00Z",
                            "updated_at": "2026-03-01T12:05:00Z",
                            "cancelled_at": "2026-03-01T12:10:00Z",
                            "line_items": [{"sku": "CANCELLED", "quantity": 5, "price": "10.0"}],
                        },
                    ]
                },
            )
        if "system_status" in url:
            return _FakeResponse(200, {"environment": {}})
        return _FakeResponse(
            200,
            [
                {
                    "status": "completed",
                    "date_created": "2026-03-02T09:00:00",
                    "date_modified": "2026-03-02T09:05:00",
                    "line_items": [{"sku": "WOO-1", "name": "Mug", "quantity": 2, "total": "24.00"}],
                }
            ],
        )

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    sh = ShopifyConnector(
        config={"shop_domain": "urbanmart.myshopify.com"},
        credentials={"access_token": "shpat_ro_123"},
    )
    assert sh.test_connection().ok is True
    sh_fetch = sh.fetch(since="2026-02-28T00:00:00Z")
    assert len(sh_fetch.sales_df) == 1
    assert sh_fetch.sales_df.iloc[0]["item_id"] == "TEE-BLK-M"
    assert "customer" not in sh_fetch.sales_df.columns

    woo = WooCommerceConnector(
        config={"store_url": "https://shop.example.com"},
        credentials={"consumer_key": "ck_ro", "consumer_secret": "cs_ro"},
    )
    assert woo.test_connection().ok is True
    woo_fetch = woo.fetch()
    assert len(woo_fetch.sales_df) == 1
    assert woo_fetch.sales_df.iloc[0]["item_id"] == "WOO-1"


def test_tally_xml_parser_and_local_agent_extractor():
    from tally_agent import extract_tally_sales_records

    sample_xml = b"""
    <ENVELOPE>
      <BODY>
        <DATA>
          <VOUCHER>
            <DATE>20260401</DATE>
            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <PARTYLEDGERNAME>Rahul Sharma</PARTYLEDGERNAME>
            <GODOWNNAME>Delhi Godown</GODOWNNAME>
            <ALLINVENTORYENTRIES.LIST>
              <STOCKITEMNAME>Basmati Rice 5kg</STOCKITEMNAME>
              <STOCKGROUP>Groceries</STOCKGROUP>
              <ACTUALQTY>12 Nos</ACTUALQTY>
              <RATE>450.00/Nos</RATE>
              <AMOUNT>5400.00</AMOUNT>
            </ALLINVENTORYENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <DATE>20260401</DATE>
            <VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
          </VOUCHER>
        </DATA>
      </BODY>
    </ENVELOPE>
    """
    df = parse_tally_xml_bytes(sample_xml)
    assert len(df) == 1
    assert df.iloc[0]["date"] == "2026-04-01"
    assert df.iloc[0]["stock_item"] == "Basmati Rice 5kg"
    assert df.iloc[0]["qty"] == 12.0

    agent_rows = extract_tally_sales_records(sample_xml)
    assert len(agent_rows) == 1
    assert "Rahul Sharma" not in str(agent_rows)
    assert TallyExportConnector(config={"agent_mode": True}).test_connection().ok is True


@pytest.mark.asyncio
async def test_phase3_presets_endpoint_and_tally_xml_upload(client):
    analyst = await _login(client, "analyst@ssip.example.com", "AnalystPass123!")
    headers = {"Authorization": f"Bearer {analyst['access_token']}"}

    presets = await client.get("/api/v1/connections/templates/presets", headers=headers)
    assert presets.status_code == 200
    body = presets.json()["presets"]
    for key in ("tally", "busy", "marg", "zoho_inventory", "odoo"):
        assert key in body
        assert "mapping" in body[key]
        assert key in ERP_PRESET_TEMPLATES

    tally_xml = b"""<ENVELOPE><BODY><DATA>
      <VOUCHER>
        <DATE>20260401</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME><GODOWNNAME>MAIN</GODOWNNAME>
        <ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>TEA_500G</STOCKITEMNAME><ACTUALQTY>8 Nos</ACTUALQTY><RATE>120</RATE><AMOUNT>960</AMOUNT></ALLINVENTORYENTRIES.LIST>
      </VOUCHER>
    </DATA></BODY></ENVELOPE>"""
    up = await client.post(
        "/api/v1/uploads",
        files={"file": ("tally_daybook.xml", tally_xml, "application/xml")},
        headers=headers,
    )
    assert up.status_code == 201, up.text
    assert up.json()["suggested_mapping"]["item_id"] == "stock_item"
