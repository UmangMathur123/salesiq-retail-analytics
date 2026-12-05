# SSIP Architecture & Design Notes

## System Architecture

```mermaid
flowchart LR
    UI["React Dashboard (Desktop First)"] -->|"/api/v1 REST + JSON/CSV"| API["FastAPI Backend"]
    API -->|"Read / Write"| PG[("PostgreSQL")]
    API -->|"Cache (forecast_run_id keys)"| Redis[("Redis")]
    API -->|"Enqueue Long Tasks"| Redis
    Worker["Prefect / Queue Worker"] -->|"Pull Jobs"| Redis
    Worker -->|"Ingest, Train, Score, Monitor"| PG
    Worker -->|"Track Runs & Artifacts"| MLflow["MLflow Registry"]
    API -->|"Read-Only Tools Only"| AI["AI Analyst"]
```

## Reduced-Scope WRMSSE Documentation (MLR-04)

In full M5, WRMSSE evaluates 42,840 series across 12 hierarchy levels weighted by the last 28 training days' dollar sales.
For the pilot scope (`CA_1`, `FOODS`, configurable via `SCOPE_STORES` and `SCOPE_CATEGORIES`), SSIP computes WRMSSE over the active hierarchy levels (`item`, `department`, `category`, `store`, and `state`/`total` when multiple stores exist), weighting each series by its dollar sales in the last 28 days prior to each evaluation window, normalized across levels. Because the series count and levels are a strict subset of M5, **pilot WRMSSE is strictly internal and not comparable to the Kaggle M5 leaderboard**.

## Pre-Launch Missing Price Rule (Sec 5.3)

- `sell_price` is never imputed with `0`.
- Weeks before an item's first recorded `sell_price` in `sell_prices.csv` are flagged `pre_launch = True` and excluded from revenue estimation and price-elasticity calculations (`sell_price = NaN` in feature engineering, `price_missing_flag = 1`).
- Unexpected mid-series price gaps after launch are forward-filled from the most recent valid observed weekly price and flagged `price_imputed_flag = 1`.
