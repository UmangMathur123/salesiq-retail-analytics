"""Phase 3 Connectors: Google Sheets, Shopify, WooCommerce, Tally XML/Excel, and ERP preset templates."""

import io
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import defusedxml.ElementTree as ET
import httpx
import pandas as pd

from app.connectors.base import (
    ConnectionTestResult,
    Connector,
    ConnectorCapabilities,
    FetchResult,
    SchemaDiscoveryResult,
)
from app.connectors.canonical import suggest_column_mapping
from app.connectors.file_upload import read_uploaded_dataframe
from app.connectors.registry import register_connector

GOOGLE_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
MAX_PUBLIC_SHEET_BYTES = 25 * 1024 * 1024
_SHEET_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,128}$")
_GOOGLE_DOCS_URL_RE = re.compile(
    r"^/spreadsheets/d/(?:(?P<pub>e)/(?P<pub_id>[a-zA-Z0-9_-]+)|(?P<sheet_id>[a-zA-Z0-9_-]+))(?:[/?#].*)?$"
)


def parse_google_sheet_link(raw_link_or_id: str) -> dict[str, str | None]:
    """Parse a Google Sheets URL or bare Spreadsheet ID safely (SSRF-restricted to docs.google.com)."""
    value = (raw_link_or_id or "").strip()
    if not value:
        raise ValueError("Google Sheet link or Spreadsheet ID is required.")

    if "://" not in value:
        if not _SHEET_ID_RE.match(value):
            raise ValueError("Enter a valid Google Sheet link (https://docs.google.com/spreadsheets/...) or Spreadsheet ID.")
        return {"spreadsheet_id": value, "published_id": None, "gid": None}

    parsed = urlparse(value)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != "docs.google.com":
        raise ValueError("Only https://docs.google.com/spreadsheets/... links are allowed for Google Sheets.")

    match = _GOOGLE_DOCS_URL_RE.match(parsed.path or "")
    if not match:
        raise ValueError("Could not find a Google Sheet ID in that URL. Paste the full sheet link from your browser.")

    query_params = parse_qs(parsed.query)
    frag_params = parse_qs(parsed.fragment)
    raw_gid = (query_params.get("gid") or frag_params.get("gid") or [None])[0]
    gid = str(raw_gid).strip() if raw_gid and str(raw_gid).strip().isdigit() else None

    return {
        "spreadsheet_id": match.group("sheet_id"),
        "published_id": match.group("pub_id"),
        "gid": gid,
    }


def _is_safe_google_sheet_redirect(url: str) -> tuple[bool, bool]:
    """Return (is_allowed_google_host, is_google_login_wall) for redirect URLs."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https":
        return False, False
    if host == "accounts.google.com":
        return False, True
    allowed = host == "docs.google.com" or host.endswith(".googleusercontent.com") or host == "googleusercontent.com"
    return allowed, False

# Ready-made mapping templates for Indian & global ERPs / accounting exports (Phase 3)
ERP_PRESET_TEMPLATES: dict[str, dict[str, Any]] = {
    "tally": {
        "name": "TallyPrime / Tally.ERP 9 Sales Export",
        "connector_type": "tally_export",
        "date_format": "%Y-%m-%d",
        "wide_format": False,
        "mapping": {
            "date": "date",
            "store_id": "godown",
            "item_id": "stock_item",
            "item_name": "stock_item",
            "category": "stock_group",
            "units": "qty",
            "price": "rate",
            "revenue": "amount",
        },
    },
    "busy": {
        "name": "Busy Accounting Item-Wise Sales Export",
        "connector_type": "file_upload",
        "date_format": "%d-%m-%Y",
        "wide_format": False,
        "mapping": {
            "date": "Voucher Date",
            "store_id": "Material Centre",
            "item_id": "Item Name",
            "item_name": "Item Name",
            "category": "Item Group",
            "units": "Qty",
            "price": "Price",
            "revenue": "Amount",
        },
    },
    "marg": {
        "name": "Marg ERP Sales Register Export",
        "connector_type": "file_upload",
        "date_format": "%d/%m/%Y",
        "wide_format": False,
        "mapping": {
            "date": "Bill Date",
            "store_id": "Branch",
            "item_id": "Product Code",
            "item_name": "Product Name",
            "category": "Company",
            "units": "Quantity",
            "price": "Rate",
            "revenue": "Net Amount",
        },
    },
    "zoho_inventory": {
        "name": "Zoho Inventory Invoices / Sales Export",
        "connector_type": "file_upload",
        "date_format": "%Y-%m-%d",
        "wide_format": False,
        "mapping": {
            "date": "Invoice Date",
            "store_id": "Warehouse Name",
            "item_id": "SKU",
            "item_name": "Item Name",
            "category": "Category Name",
            "units": "Quantity",
            "price": "Item Price",
            "revenue": "Item Total",
        },
    },
    "odoo": {
        "name": "Odoo Sales Order Lines Export",
        "connector_type": "file_upload",
        "date_format": "%Y-%m-%d",
        "wide_format": False,
        "mapping": {
            "date": "Order Date",
            "store_id": "Warehouse",
            "item_id": "Product/Internal Reference",
            "item_name": "Product/Name",
            "category": "Product/Product Category",
            "units": "Quantity",
            "price": "Unit Price",
            "revenue": "Subtotal",
        },
    },
}


def parse_tally_qty(raw_qty: str | None) -> float:
    """Extract numeric quantity from Tally strings like '12 Nos' or '5.50 kg'."""
    if not raw_qty:
        return 0.0
    m = re.search(r"-?\d+(?:\.\d+)?", str(raw_qty).replace(",", ""))
    return float(m.group(0)) if m else 0.0


def parse_tally_xml_bytes(xml_bytes: bytes, default_godown: str = "MAIN_GODOWN") -> pd.DataFrame:
    """Safely parse TallyPrime / Tally.ERP 9 XML export into tabular item-level sales rows."""
    root = ET.fromstring(xml_bytes)
    rows: list[dict[str, Any]] = []

    for voucher in root.findall(".//VOUCHER"):
        vtype = (voucher.findtext("VOUCHERTYPENAME") or "").strip().lower()
        if vtype and "sales" not in vtype and "pos" not in vtype:
            continue
        raw_date = (voucher.findtext("DATE") or "").strip()
        if len(raw_date) == 8 and raw_date.isdigit():
            iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        else:
            iso_date = raw_date
        godown_v = (voucher.findtext("GODOWNNAME") or default_godown).strip() or default_godown

        entries = voucher.findall(".//ALLINVENTORYENTRIES.LIST") + voucher.findall(".//INVENTORYENTRIES.LIST")
        for item_el in entries:
            item_name = (item_el.findtext("STOCKITEMNAME") or "").strip()
            if not item_name:
                continue
            qty_str = item_el.findtext("BILLEDQTY") or item_el.findtext("ACTUALQTY")
            units = abs(parse_tally_qty(qty_str))
            rate = abs(parse_tally_qty(item_el.findtext("RATE")))
            amount = abs(parse_tally_qty(item_el.findtext("AMOUNT")))
            godown = (item_el.findtext(".//GODOWNNAME") or godown_v or default_godown).strip() or default_godown
            group = (item_el.findtext("STOCKGROUP") or "TALLY_ITEMS").strip() or "TALLY_ITEMS"
            rows.append(
                {
                    "date": iso_date,
                    "godown": godown,
                    "stock_item": item_name,
                    "stock_group": group,
                    "qty": units,
                    "rate": rate if rate > 0 else (round(amount / units, 4) if units > 0 else None),
                    "amount": amount if amount > 0 else (round(units * rate, 2) if rate > 0 else None),
                }
            )
    return pd.DataFrame(rows)


@register_connector
class GoogleSheetsConnector(Connector):
    """Read-only Google Sheets connector supporting share links and OAuth tokens."""

    capabilities = ConnectorCapabilities(
        source_type="google_sheets",
        display_name="Google Sheets",
        group="Business software",
        supports_incremental=False,
        supports_live=False,
        description="Connect via Google Sheet link (Anyone with link) or read-only OAuth.",
    )

    def _has_oauth_token(self) -> bool:
        token = self.credentials.get("access_token") or self.credentials.get("oauth_token") or ""
        return bool(str(token).strip())

    def _headers(self) -> dict[str, str]:
        token = self.credentials.get("access_token") or self.credentials.get("oauth_token") or ""
        if not token:
            raise ValueError("Google OAuth access token is required (spreadsheets.readonly scope).")
        return {"Authorization": f"Bearer {token}"}

    def _resolve_target(self) -> dict[str, str | None]:
        raw = str(self.config.get("spreadsheet_url") or self.config.get("spreadsheet_id") or "").strip()
        target = parse_google_sheet_link(raw)
        cfg_gid = str(self.config.get("gid") or "").strip()
        if not target["gid"] and cfg_gid.isdigit():
            target["gid"] = cfg_gid
        return target

    def _public_csv_url(self, target: dict[str, str | None]) -> str:
        gid = target.get("gid")
        if target.get("published_id"):
            url = f"https://docs.google.com/spreadsheets/d/e/{target['published_id']}/pub?output=csv"
        else:
            url = f"https://docs.google.com/spreadsheets/d/{target['spreadsheet_id']}/export?format=csv"
        if gid:
            url = f"{url}&gid={gid}"
        return url

    def _fetch_public_csv_df(self) -> pd.DataFrame:
        target = self._resolve_target()
        url = self._public_csv_url(target)
        private_msg = (
            "Could not read this Google Sheet from the link alone. Set Share settings to "
            "'Anyone with the link can view' (or 'Publish to web'), or use Read-Only OAuth mode."
        )
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                current_url = url
                resp: httpx.Response | None = None
                for _ in range(6):
                    resp = client.get(current_url)
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location") or ""
                        if not loc:
                            break
                        allowed, is_login = _is_safe_google_sheet_redirect(loc)
                        if is_login:
                            raise ValueError(private_msg)
                        if not allowed:
                            raise ValueError("Unexpected redirect while fetching Google Sheet.")
                        current_url = loc
                        continue
                    break
        except ValueError:
            raise
        except httpx.HTTPError as exc:
            raise ValueError("Could not reach Google Sheets. Check internet connectivity and the link.") from exc

        if resp is None:
            raise ValueError("No response received from Google Sheets.")
        if resp.status_code in (401, 403):
            raise ValueError(private_msg)
        if resp.status_code == 404:
            raise ValueError("Google Sheet not found. Verify the link and sheet tab (gid).")
        if resp.status_code != 200:
            raise ValueError(f"Could not read Google Sheet (HTTP {resp.status_code}).")

        content_bytes = resp.content
        if len(content_bytes) > MAX_PUBLIC_SHEET_BYTES:
            raise ValueError("Google Sheet CSV exceeds the 25 MB limit.")

        text = resp.text
        stripped_head = text.lstrip()[:64].lower()
        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/html" in ctype or stripped_head.startswith("<!doctype") or stripped_head.startswith("<html"):
            raise ValueError(private_msg)

        if not text.strip():
            return pd.DataFrame()
        df = pd.read_csv(io.StringIO(text))
        df.columns = [str(c).strip() for c in df.columns]
        return df

    def test_connection(self) -> ConnectionTestResult:
        try:
            target = self._resolve_target()
        except ValueError as exc:
            return ConnectionTestResult(ok=False, message=str(exc))

        if not self._has_oauth_token():
            try:
                df = self._fetch_public_csv_df()
            except ValueError as exc:
                return ConnectionTestResult(ok=False, message=str(exc))
            if df.empty or len(df.columns) == 0:
                return ConnectionTestResult(ok=False, message="Connected to the Google Sheet link, but no data rows were found.")
            return ConnectionTestResult(
                ok=True,
                message=f"Connected to Google Sheet via link ({len(df)} rows, {len(df.columns)} columns).",
                warnings=["Link-only read-only mode active ('Anyone with the link can view')."],
                details={
                    "mode": "public_link",
                    "spreadsheet_id": target.get("spreadsheet_id"),
                    "gid": target.get("gid"),
                    "rows": len(df),
                    "columns": len(df.columns),
                },
            )

        sheet_id = target.get("spreadsheet_id")
        if not sheet_id:
            return ConnectionTestResult(
                ok=False,
                message="Published '/d/e/...' links work in Link-only mode without an OAuth token.",
            )
        scope = self.credentials.get("scope", GOOGLE_READONLY_SCOPE)
        warnings = []
        if "spreadsheets.readonly" not in scope:
            warnings.append(f"Use read-only OAuth scope ({GOOGLE_READONLY_SCOPE}) for least privilege.")
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
        with httpx.Client(timeout=15) as client:
            resp = client.get(
                url, headers=self._headers(), params={"fields": "properties.title,sheets.properties.title"}
            )
        if resp.status_code != 200:
            return ConnectionTestResult(
                ok=False,
                message="Could not access the Google Sheet. Verify the Spreadsheet link/ID and OAuth token.",
            )
        title = resp.json().get("properties", {}).get("title", "Google Sheet")
        return ConnectionTestResult(
            ok=True,
            message=f"Connected to '{title}' (read-only).",
            warnings=warnings,
            details={"title": title, "scope": GOOGLE_READONLY_SCOPE, "mode": "oauth"},
        )

    def discover_schema(self) -> SchemaDiscoveryResult:
        df = self.fetch().sales_df
        cols = [{"name": str(c), "type": "string"} for c in df.columns]
        entity_name = str(self.config.get("sheet_range") or self.config.get("spreadsheet_url") or "Sheet1")
        return SchemaDiscoveryResult(
            entities=[{"name": entity_name, "columns": cols}],
            suggested_mapping=suggest_column_mapping([str(c) for c in df.columns]),
            sample_rows=df.head(20).fillna("").astype(str).to_dict(orient="records"),
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        if not self._has_oauth_token():
            return FetchResult(sales_df=self._fetch_public_csv_df())

        target = self._resolve_target()
        sheet_id = target.get("spreadsheet_id")
        if not sheet_id:
            raise ValueError("Published '/d/e/...' links do not require an OAuth token.")
        sheet_range = str(self.config.get("sheet_range") or "Sheet1!A1:Z50000").strip()
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{sheet_range}"
        with httpx.Client(timeout=20) as client:
            resp = client.get(url, headers=self._headers())
        resp.raise_for_status()
        values = resp.json().get("values", [])
        if len(values) < 2:
            return FetchResult(sales_df=pd.DataFrame())
        headers = [str(h).strip() for h in values[0]]
        padded = [r + [""] * (len(headers) - len(r)) for r in values[1:]]
        df = pd.DataFrame(padded, columns=headers)
        return FetchResult(sales_df=df)


@register_connector
class ShopifyConnector(Connector):
    """Read-only Shopify Admin API connector (orders & products)."""

    capabilities = ConnectorCapabilities(
        source_type="shopify",
        display_name="Shopify",
        group="Online stores",
        supports_incremental=True,
        supports_live=True,
        description="Read-only orders & product demand sync from Shopify Admin API.",
    )

    def _base_url(self) -> str:
        domain = str(self.config.get("shop_domain", "")).strip().rstrip("/")
        domain = re.sub(r"^https?://", "", domain)
        ver = str(self.config.get("api_version", "2024-10")).strip()
        if not domain:
            raise ValueError("Shopify shop_domain (e.g. my-store.myshopify.com) is required.")
        return f"https://{domain}/admin/api/{ver}"

    def _headers(self) -> dict[str, str]:
        token = self.credentials.get("access_token") or self.credentials.get("api_key") or ""
        if not token:
            raise ValueError("Shopify read-only Admin API access token is required.")
        return {"X-Shopify-Access-Token": token}

    def test_connection(self) -> ConnectionTestResult:
        with httpx.Client(timeout=15) as client:
            resp = client.get(f"{self._base_url()}/shop.json", headers=self._headers())
        if resp.status_code != 200:
            return ConnectionTestResult(
                ok=False,
                message="Could not connect to Shopify. Check the store domain and read-only token.",
            )
        shop_name = resp.json().get("shop", {}).get("name", "Shopify Store")
        return ConnectionTestResult(ok=True, message=f"Connected to Shopify store '{shop_name}'.")

    def discover_schema(self) -> SchemaDiscoveryResult:
        df = self.fetch().sales_df
        cols = [{"name": str(c), "type": "string"} for c in df.columns]
        return SchemaDiscoveryResult(
            entities=[{"name": "orders_line_items", "columns": cols}],
            suggested_mapping=suggest_column_mapping([str(c) for c in df.columns]),
            sample_rows=df.head(20).fillna("").astype(str).to_dict(orient="records"),
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        params: dict[str, Any] = {"status": "any", "limit": 250}
        if since:
            params["updated_at_min"] = since
        with httpx.Client(timeout=20) as client:
            resp = client.get(f"{self._base_url()}/orders.json", headers=self._headers(), params=params)
        resp.raise_for_status()
        orders = resp.json().get("orders", [])
        store_id = str(self.config.get("shop_domain", "SHOPIFY_STORE")).split(".")[0]
        rows: list[dict[str, Any]] = []
        max_updated = since
        for order in orders:
            created = str(order.get("created_at", ""))[:10]
            updated = str(order.get("updated_at", ""))
            if updated and (not max_updated or updated > max_updated):
                max_updated = updated
            if order.get("cancelled_at"):
                continue
            loc = str(order.get("location_id") or store_id)
            for li in order.get("line_items", []):
                sku = str(li.get("sku") or li.get("product_id") or li.get("title") or "").strip()
                if not sku:
                    continue
                qty = float(li.get("quantity") or 0)
                price = float(li.get("price") or 0)
                rows.append(
                    {
                        "date": created,
                        "store_id": loc,
                        "item_id": sku,
                        "item_name": str(li.get("title") or sku),
                        "category": str(li.get("vendor") or "SHOPIFY"),
                        "units": qty,
                        "price": price,
                        "revenue": round(qty * price, 2),
                    }
                )
        return FetchResult(sales_df=pd.DataFrame(rows), next_cursor=max_updated)


@register_connector
class WooCommerceConnector(Connector):
    """Read-only WooCommerce REST API v3 connector."""

    capabilities = ConnectorCapabilities(
        source_type="woocommerce",
        display_name="WooCommerce",
        group="Online stores",
        supports_incremental=True,
        supports_live=True,
        description="Read-only orders & product sales sync from WooCommerce REST API v3.",
    )

    def _auth(self) -> tuple[str, str]:
        ck = str(self.credentials.get("consumer_key") or "").strip()
        cs = str(self.credentials.get("consumer_secret") or "").strip()
        if not ck or not cs:
            raise ValueError("WooCommerce consumer_key and consumer_secret (read-only) are required.")
        return ck, cs

    def _base_url(self) -> str:
        url = str(self.config.get("store_url", "")).strip().rstrip("/")
        if not url.startswith(("https://", "http://")):
            raise ValueError("WooCommerce store_url must start with https:// or http://.")
        return f"{url}/wp-json/wc/v3"

    def test_connection(self) -> ConnectionTestResult:
        with httpx.Client(timeout=15) as client:
            resp = client.get(f"{self._base_url()}/system_status", auth=self._auth())
        if resp.status_code not in (200, 404):
            return ConnectionTestResult(
                ok=False,
                message="Could not authenticate with WooCommerce. Check store URL and read-only API keys.",
            )
        return ConnectionTestResult(ok=True, message="Connected to WooCommerce store.")

    def discover_schema(self) -> SchemaDiscoveryResult:
        df = self.fetch().sales_df
        cols = [{"name": str(c), "type": "string"} for c in df.columns]
        return SchemaDiscoveryResult(
            entities=[{"name": "wc_orders", "columns": cols}],
            suggested_mapping=suggest_column_mapping([str(c) for c in df.columns]),
            sample_rows=df.head(20).fillna("").astype(str).to_dict(orient="records"),
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        params: dict[str, Any] = {"per_page": 100}
        if since:
            params["modified_after"] = since
        with httpx.Client(timeout=20) as client:
            resp = client.get(f"{self._base_url()}/orders", auth=self._auth(), params=params)
        resp.raise_for_status()
        orders = resp.json()
        rows: list[dict[str, Any]] = []
        max_mod = since
        for order in orders:
            if order.get("status") in ("cancelled", "refunded", "failed"):
                continue
            created = str(order.get("date_created", ""))[:10]
            mod = str(order.get("date_modified", ""))
            if mod and (not max_mod or mod > max_mod):
                max_mod = mod
            for li in order.get("line_items", []):
                sku = str(li.get("sku") or li.get("product_id") or li.get("name") or "").strip()
                if not sku:
                    continue
                qty = float(li.get("quantity") or 0)
                total = float(li.get("total") or 0)
                price = float(li.get("price") or (total / qty if qty > 0 else 0))
                rows.append(
                    {
                        "date": created,
                        "store_id": "WOOCOMMERCE",
                        "item_id": sku,
                        "item_name": str(li.get("name") or sku),
                        "category": "WOOCOMMERCE",
                        "units": qty,
                        "price": round(price, 4),
                        "revenue": round(total, 2),
                    }
                )
        return FetchResult(sales_df=pd.DataFrame(rows), next_cursor=max_mod)


@register_connector
class TallyExportConnector(Connector):
    """TallyPrime / Tally.ERP 9 XML & Excel export connector (plus local agent target)."""

    capabilities = ConnectorCapabilities(
        source_type="tally_export",
        display_name="Tally (XML / Excel / Local Agent)",
        group="Business software",
        supports_incremental=True,
        supports_live=True,
        description="Import TallyPrime XML/Excel sales exports or stream from the local SalesIQ Connector Agent.",
    )

    def test_connection(self) -> ConnectionTestResult:
        path = Path(self.config.get("stored_path", ""))
        if path.exists():
            return ConnectionTestResult(ok=True, message="Tally export file is ready for import.")
        if self.config.get("agent_mode"):
            return ConnectionTestResult(
                ok=True,
                message="Configured for SalesIQ Local Tally Agent push over HTTPS.",
                warnings=[
                    "Unsupported in Tally directly: cloud pull without the local Windows agent, "
                    "non-inventory accounting-only vouchers, and real-time webhook push from Tally."
                ],
            )
        return ConnectionTestResult(ok=False, message="Provide a Tally XML/Excel export or enable Local Agent mode.")

    def discover_schema(self) -> SchemaDiscoveryResult:
        df = self.fetch().sales_df
        cols = [{"name": str(c), "type": "string"} for c in df.columns]
        return SchemaDiscoveryResult(
            entities=[{"name": "tally_vouchers", "columns": cols}],
            suggested_mapping=ERP_PRESET_TEMPLATES["tally"]["mapping"]
            if not df.empty and "stock_item" in df.columns
            else suggest_column_mapping([str(c) for c in df.columns]),
            sample_rows=df.head(20).fillna("").astype(str).to_dict(orient="records"),
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        path = Path(self.config.get("stored_path", ""))
        if not path.exists():
            return FetchResult(sales_df=pd.DataFrame())
        if path.suffix.lower() == ".xml":
            df = parse_tally_xml_bytes(path.read_bytes())
        else:
            df, _, _ = read_uploaded_dataframe(path, "xlsx" if path.suffix.lower() == ".xlsx" else "csv")
        return FetchResult(sales_df=df)
