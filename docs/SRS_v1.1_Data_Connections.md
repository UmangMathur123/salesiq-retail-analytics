# SRS Addendum v1.1 — Data Connections & Multi-Workspace Module

**Baseline:** Extends [SSIP SRS v1.0](architecture.md) to support bring-your-own business data across files, SQL databases, SaaS/accounting apps, and live ingestion feeds.

---

## 1. New Functional Requirements

| ID | The system shall | Priority |
|---|---|---|
| FR-31 | Normalize all ingested data sources into an internal source-independent canonical schema (`sales`, `items`, `stores`, and optional inventory/promo fields) via a pluggable `Connector` registry | Must |
| FR-32 | Support safe CSV and Excel (`.xlsx`) upload (size limit, file-type & header check, no macro execution, sanitized filenames) with 20-row preview, encoding/delimiter/date auto-detection, and wide-to-long unpivoting | Must |
| FR-33 | Let Analyst/Admin users map source columns to canonical fields with auto-suggestions, save reusable mapping templates, and review a Data-Quality Report (`Ready` / `Ready with warnings` / `Not enough data`, minimum history rule stated) | Must |
| FR-34 | Store every import/sync as an immutable versioned `Dataset` (`version_num`, `checksum`) without overwriting prior version metadata | Must |
| FR-35 | Support PostgreSQL, MySQL/MariaDB, and SQL Server connections with encrypted credentials, read-only user verification warnings, table/view browsing, and a single parameterised `SELECT` guard with timeout and row cap | Must |
| FR-36 | Support Google Sheets (read-only OAuth), Shopify, WooCommerce, Tally (XML/Excel + local Windows Connector Agent over HTTPS), and export mapping presets for Busy, Marg, Zoho Inventory, and Odoo | Should |
| FR-37 | Provide per-connection sync schedules (`manual`, `hourly`, `daily`) via Prefect, incremental cursor tracking, idempotent late/corrected record updates, HMAC-signed webhooks, and `POST /api/v1/ingest/sales` with API-key auth & per-row error reporting | Should |
| FR-38 | Isolate all data, connections, models, forecasts, alerts, and audit logs by `workspace_id`, provide an onboarding wizard (including M5 sample option), and distinguish real vs `Simulated` inventory fields | Must |

## 2. New Non-Functional Requirements

| ID | Area | Requirement |
|---|---|---|
| NFR-19 | Security | Connection credentials and webhook secrets are encrypted at rest (`Fernet` AES-128-CBC + HMAC-SHA256), never logged, and never returned in API responses |
| NFR-20 | SSRF Protection | Database connections to private/loopback/link-local IP ranges are blocked in hosted mode unless explicitly allow-listed (`ALLOWED_DB_HOSTS`) |
| NFR-21 | Privacy | Personal customer fields (`customer_name`, `email`, `phone`, `address`, etc.) are automatically stripped and logged as ignored |
| NFR-22 | Usability & Transparency | Errors display plain-language recovery guidance (no raw stack traces), and UI clearly shows `Data fresh as of <timestamp>` alongside batch forecast update disclosure |

## 3. New & Updated Logical Database Tables

- **`workspaces`**: `workspace_id` (PK), `name`, `slug`, `created_at`
- **Multi-tenant isolation:** `workspace_id` added and indexed on `users`, `items`, `stores`, `calendar`, `daily_sales`, `weekly_prices`, `pipeline_runs`, `model_versions`, `forecasts`, `scenarios`, `inventory_inputs`, `recommendations`, `alerts`, `audit_log`, `jobs`
- **`data_connections`**: `connection_id`, `workspace_id`, `name`, `connector_type`, `group_name`, `config_json`, `encrypted_credentials`, `webhook_secret_enc`, `status`, `schedule_mode`, `cursor_field`, `cursor_value`, `last_sync_at`, `next_run_at`, `row_count`, `consecutive_failures`
- **`mapping_templates`**: `template_id`, `workspace_id`, `name`, `connector_type`, `mapping_json`, `date_format`, `wide_format`
- **`uploads`**: `upload_id`, `workspace_id`, `connection_id`, `stored_path`, `sanitized_name`, `file_type`, `size_bytes`, `sha256`, `detected_encoding`, `detected_delimiter`, `detected_date_format`, `is_wide_format`, `columns_json`, `preview_json`
- **`datasets`**: `dataset_id`, `workspace_id`, `connection_id`, `version_num`, `checksum`, `row_count`, `series_count`, `date_min`, `date_max`, `verdict`, `quality_report_json`, `data_fresh_as_of`, `is_active`
- **`connection_runs`**: `run_id`, `workspace_id`, `connection_id`, `status`, `rows_added`, `rows_updated`, `rows_rejected`, `errors_json`, `cursor_before`, `cursor_after`, `started_at`, `finished_at`
- **`workspace_api_keys`**: `key_id`, `workspace_id`, `name`, `key_prefix`, `key_hash`, `active`, `created_by`

## 4. New REST API Endpoints (`/api/v1`)

| Method & Path | Purpose | Roles |
|---|---|---|
| `GET /connections/catalog`, `GET /connections/templates/presets` | List connector plugins & ERP presets | All |
| `POST /connections`, `GET /connections`, `PATCH /connections/{id}`, `DELETE /connections/{id}` | Manage workspace connections | GET: All; Mutate: Analyst, Admin |
| `POST /connections/{id}/test`, `GET /connections/{id}/schema` | Test connectivity & browse schema | Test: Analyst, Admin; Schema: All |
| `POST /connections/{id}/sync`, `GET /connections/{id}/runs` | Trigger sync & inspect sync history | Sync: Analyst, Admin; Runs: All |
| `POST /uploads`, `GET /uploads/{id}/preview` | Upload CSV/XLSX/Tally XML & 20-row preview | Upload: Analyst, Admin; Preview: All |
| `PUT /mappings`, `GET /mappings` | Save mapping template & import versioned dataset | PUT: Analyst, Admin; GET: All |
| `GET /datasets`, `GET /datasets/{id}/quality-report` | List dataset versions & quality verdict | All |
| `POST /api-keys`, `GET /api-keys`, `DELETE /api-keys/{id}` | Manage workspace ingestion keys | Analyst, Admin |
| `POST /ingest/sales` | Public batch sales ingestion (`X-API-Key`) | Workspace API Key |
| `POST /webhooks/{connection_id}` | HMAC-SHA256 signed push ingestion | Signed Webhook |
| `GET /workspaces/current`, `POST /workspaces/register`, `POST /workspaces/sample-m5`, `POST /onboarding/forecast` | Workspace isolation, onboarding & M5 sample loader | Current: All; Register: Public; Onboard/Sample: Analyst, Admin |

## 5. Additional Risks & Mitigations

| Risk | Mitigation |
|---|---|
| SSRF against cloud metadata or internal services via DB connection form | Block private/loopback/link-local IPs in hosted mode; require explicit allow-list for self-hosted deployments |
| SQL injection or destructive queries via custom SQL input | Restrict to single `SELECT`/`WITH` statement, block DDL/DML keywords, enforce statement timeout & row cap, parameterise cursors |
| Malicious/macro-laden spreadsheet uploads | Strict extension + magic-header + size checks, UUID internal storage, `openpyxl` `read_only=True, data_only=True`, no formula execution |
| Cross-workspace data leakage | Enforce `workspace_id` filtering on every API query, cache key, ML load, and automated cross-tenant integration tests |
| Tally desktop unavailability or accounting-only vouchers | Documented local agent limitations; skip non-inventory vouchers cleanly; queue/retry cursor safely |
