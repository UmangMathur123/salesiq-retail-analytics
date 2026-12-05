# Smart Sales Intelligence Platform (SSIP)

An end-to-end retail demand forecasting, forecast explainability, and inventory decision-support platform built to the [SRS](docs/architecture.md) specification.

> **Research Question:** Does a more accurate forecast also lower simulated inventory cost?

## Features Implemented (v1.0)
- **Authentication, RBAC & Audit (FR-01 to FR-04):** Email/password auth with Argon2id hashing, revocable sessions with expiry, rate-limited login, CSRF support, `Viewer` / `Analyst` / `Admin` permissions, and full audit log.
- **Data Pipeline & Leakage Protection (FR-05 to FR-08, MLR-02):** M5 ingestion (`sales_train_evaluation.csv`, `calendar.csv`, `sell_prices.csv`), strict schema/key/duplicate/gap/negative validation, atomic runs (failed runs keep previous results live), pre-launch missing price rule (never zero-filled), lag/rolling/calendar/price features with automated zero-leakage tests, and idempotent replay.
- **Forecasting, Hierarchy & Explainability (FR-09 to FR-15, Sec 6):**
  - Series demand classification (`smooth`, `erratic`, `intermittent`, `lumpy`).
  - Candidate models: Seasonal Naive, ETS, Croston/TSB (intermittent), and LightGBM (point/Tweedie + quantile objectives).
  - Rolling time-ordered backtests (`d_1830..d_1913` or configurable windows), WRMSSE (reduced scope documented), MAE, pinball loss, 80% coverage, and bias.
  - Conformal interval calibration from past residuals only.
  - Hierarchical reconciliation (non-negative, additivity gap <= 0.01 units across item, department, category, store, state, total).
  - Plain-language SHAP feature attributions labelled as model explanations before reconciliation.
- **Decision Support & Inventory Simulation (FR-16 to FR-22):**
  - Price what-if comparison within observed price range, labelled as model estimates with low-variance warnings.
  - Safety stock (cumulative lead-time uncertainty), ROP, and suggested order quantity with `[Simulated]` labelling.
  - Policy simulator comparing fill rate, stock-out days, average stock, and total cost against a moving-average baseline.
  - Anomaly alerts with review/dismiss workflow and CSV exports.
- **MLOps & AI Analyst (FR-23 to FR-27):**
  - MLflow-compatible run tracking, model versioning, promotion gate (`WRMSSE` + coverage + tests), Admin approval & rollback, and data/error drift monitoring.
  - Role-scoped, read-only AI Analyst with evidence citations and graceful fallback when no LLM provider is configured.

## Quick Start (Docker Compose — NFR-18)

1. **Configure environment:**
   ```bash
   cp .env.example .env
   ```
2. **Place or generate M5 dataset in `data/raw/`** (never commit raw CSVs):
   - Option A: Copy real Kaggle M5 CSVs (`sales_train_evaluation.csv`, `calendar.csv`, `sell_prices.csv`) into `data/raw/`.
   - Option B: Generate realistic M5-schema sample data for `CA_1 / FOODS`:
     ```bash
     python scripts/generate_sample_m5.py --output-dir data/raw
     ```
3. **Start the full stack:**
   ```bash
   docker compose up --build -d
   ```
4. **Initialize database & run the initial pipeline:**
   ```bash
   docker compose exec backend python scripts/bootstrap.py
   ```
5. **Open the app:**
   - Web Dashboard: http://localhost:3000
   - API Docs (OpenAPI): http://localhost:8000/docs
   - MLflow UI: http://localhost:5000

## Local Development (Without Docker)

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# Generate sample M5 data & run local SQLite/in-memory bootstrap
python scripts/generate_sample_m5.py --output-dir data/raw
python scripts/bootstrap.py --sqlite

# Start Backend
uvicorn app.main:app --reload --app-dir backend

# Start Frontend (new terminal)
cd frontend
npm install
npm run dev
```

## Running Tests

```bash
pytest --cov=backend/app --cov-report=term-missing
ruff check backend scripts
cd frontend && npm run build
```

## Default Demo Users (Created by `bootstrap.py` for Local Dev Only)
Change or disable these before any hosted deployment:
- **Admin:** `admin@ssip.example.com` / `AdminPass123!`
- **Analyst:** `analyst@ssip.example.com` / `AnalystPass123!`
- **Viewer:** `viewer@ssip.example.com` / `ViewerPass123!`
