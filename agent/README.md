# SalesIQ Local Tally Connector Agent

Lightweight local service that reads **TallyPrime / Tally.ERP 9** via its official XML-over-HTTP interface (default port `9000`) and pushes item-level sales over HTTPS to SalesIQ (`/api/v1/ingest/sales`).

## Official Tally Setup
1. Open TallyPrime and load your company.
2. Go to **F1 (Help) > Settings > Advanced Configuration** (or *F12 > Configure > Data Synchronization*).
3. Enable **HTTP Server** on port **9000**.

## Run the Agent
```bash
python agent/tally_agent.py \
  --tally-url http://localhost:9000 \
  --cloud-url https://your-salesiq-host \
  --api-key YOUR_WORKSPACE_API_KEY \
  --interval-minutes 60
```

## Unsupported / Limitations (Per Tally Architecture)
- **Tally must be open** with the target company loaded; closed companies cannot respond to port 9000 exports.
- **No native cloud OAuth or push webhook** exists in Tally; scheduled polling from this local agent is required.
- **Accounting-only vouchers** without `<ALLINVENTORYENTRIES.LIST>` stock item lines are skipped because unit demand cannot be inferred.
- Customer/party ledger names and GSTINs are stripped locally before sending data to the cloud API.
