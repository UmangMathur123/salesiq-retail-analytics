# SalesIQ Data Connections — User Guide per Connector

Every connector converts your source data into SalesIQ's canonical schema (`date`, `store_id`, `item_id`, `units`, plus optional `price`, `revenue`, `cost`, `stock_on_hand`, `open_orders`, `lead_time_days`, `promotion`). Customer personal fields (names, emails, phones, addresses) are automatically ignored for privacy.

---

## 1. CSV & Excel (.xlsx) File Upload
- **How to connect:** Open **Data > Add Connection > CSV / Excel File Upload** and select a `.csv` or `.xlsx` file (max 25 MB).
- **Auto-detection:** Delimiter (`,`, `;`, `\t`, `|`), text encoding, date format, and wide format (one column per date) are detected automatically, with a 20-row preview.
- **Versioning:** Every re-upload creates a new immutable dataset version (`v1`, `v2`, ...) without overwriting prior metadata.

## 2. PostgreSQL, MySQL / MariaDB, and SQL Server
- **Prerequisites:** Create a dedicated **READ-ONLY** database user (`SELECT` privilege only). SalesIQ warns if write privileges are detected.
- **Setup:** Enter `host`, `port` (`5432` / `3306` / `1433`), `database`, `username`, `password`, `SSL` mode, and optional `SSH tunnel` host.
- **Selection:** Pick a table/view from schema discovery or provide a **single `SELECT` query** (multiple statements and write keywords are blocked).
- **Network Safety:** Private/loopback IPs are blocked on hosted deployments (`ALLOW_PRIVATE_DB_HOSTS=false`) unless listed in `ALLOWED_DB_HOSTS`.

## 3. Google Sheets (Read-Only OAuth)
- **Scope:** Requires `https://www.googleapis.com/auth/spreadsheets.readonly` OAuth access token.
- **Setup:** Provide the **Spreadsheet ID** (from the sheet URL) and range (e.g. `Sheet1!A1:Z50000`), then map columns and run the quality check.

## 4. Shopify & WooCommerce (Online Stores)
- **Shopify:** Provide `shop_domain` (e.g. `myshop.myshopify.com`) and a read-only Admin API token (`read_orders`, `read_products`). Cancelled orders and customer PII are excluded automatically.
- **WooCommerce:** Provide `store_url` (`https://...`) and read-only REST API v3 `consumer_key` + `consumer_secret`. Supports incremental sync via `modified_after`.

## 5. TallyPrime / Tally.ERP 9 (Export + Local Connector Agent)
- **Option A — Manual Export:** Export Day Book / Sales Vouchers as XML or Excel from Tally and upload under **Files** or **Tally** (use the built-in `TALLY` mapping preset).
- **Option B — Local Agent (`agent/tally_agent.py`):**
  1. In TallyPrime, open your company and enable **HTTP Server** on port `9000` (*F1 > Settings > Advanced Configuration*).
  2. Generate an API key in **Data > Ingestion API Keys**.
  3. Run `python agent/tally_agent.py --tally-url http://localhost:9000 --cloud-url https://your-host --api-key YOUR_KEY --interval-minutes 60`.
- **Unsupported in Tally:** Cloud pull without the local agent, closed companies, accounting-only vouchers without `<ALLINVENTORYENTRIES.LIST>`, and real-time webhook push from Tally.

## 6. Busy, Marg, Zoho Inventory & Odoo (Export Templates)
- Export your item-wise sales register as CSV or `.xlsx`.
- Upload under **Data > Add Connection > CSV / Excel File Upload**, then click the **BUSY**, **MARG**, **ZOHO_INVENTORY**, or **ODOO** preset button to auto-fill canonical mappings.

## 7. REST Ingestion API & Signed Webhooks
- **REST Push (`POST /api/v1/ingest/sales`):** Send up to 5,000 JSON rows per call with header `X-API-Key: <key>`. Returns per-row validation errors (`rows_accepted`, `rows_rejected`, `errors`). Late or corrected past dates automatically update the affected period and create a new dataset version.
- **Signed Webhook (`POST /api/v1/webhooks/{connection_id}`):** Sign the raw JSON body using HMAC-SHA256 and pass header `X-SalesIQ-Signature: sha256=<hex>`.
- **Freshness Note:** Forecasts are **batch-updated** after each sync run (not per-second real-time).
