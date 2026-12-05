"""Lightweight local SalesIQ Connector Agent for TallyPrime / Tally.ERP 9.

Reads Tally's documented XML-over-HTTP interface (default http://localhost:9000)
on the shop's computer, strips party/customer PII locally, and pushes canonical
item-level sales batches over HTTPS with an API token to /api/v1/ingest/sales.
"""

import argparse
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as ET
import httpx

TALLY_TDL_REQUEST_TEMPLATE = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>SalesIQVoucherCollection</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        {company_tag}
        <SVFROMDATE TYPE="Date">{from_date}</SVFROMDATE>
        <SVTODATE TYPE="Date">{to_date}</SVTODATE>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="No" ISOPTION="No" ISINTERNAL="No" NAME="SalesIQVoucherCollection">
            <TYPE>Vouchers</TYPE>
            <BELONGSTO>Yes</BELONGSTO>
            <NATIVEMETHOD>DATE, VOUCHERTYPENAME, GODOWNNAME, ALLINVENTORYENTRIES.LIST</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>"""


def _parse_qty(raw: str | None) -> float:
    if not raw:
        return 0.0
    m = re.search(r"-?\d+(?:\.\d+)?", str(raw).replace(",", ""))
    return float(m.group(0)) if m else 0.0


def extract_tally_sales_records(xml_bytes: bytes, default_store: str = "TALLY_SHOP") -> list[dict[str, Any]]:
    """Parse Tally XML response locally into canonical sales payloads (no party/customer PII)."""
    root = ET.fromstring(xml_bytes)
    records: list[dict[str, Any]] = []
    for v in root.findall(".//VOUCHER"):
        vtype = (v.findtext("VOUCHERTYPENAME") or "").strip().lower()
        if vtype and "sales" not in vtype and "pos" not in vtype:
            continue
        raw_d = (v.findtext("DATE") or "").strip()
        if len(raw_d) == 8 and raw_d.isdigit():
            iso_d = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}"
        else:
            iso_d = raw_d
        godown_v = (v.findtext("GODOWNNAME") or default_store).strip() or default_store
        entries = v.findall(".//ALLINVENTORYENTRIES.LIST") + v.findall(".//INVENTORYENTRIES.LIST")
        for el in entries:
            item_name = (el.findtext("STOCKITEMNAME") or "").strip()
            if not item_name:
                continue
            units = abs(_parse_qty(el.findtext("BILLEDQTY") or el.findtext("ACTUALQTY")))
            rate = abs(_parse_qty(el.findtext("RATE")))
            amt = abs(_parse_qty(el.findtext("AMOUNT")))
            store = (el.findtext(".//GODOWNNAME") or godown_v or default_store).strip() or default_store
            records.append(
                {
                    "date": iso_d,
                    "store_id": store,
                    "item_id": item_name,
                    "units": units,
                    "price": rate if rate > 0 else (round(amt / units, 4) if units > 0 else None),
                    "revenue": amt if amt > 0 else (round(units * rate, 2) if rate > 0 else None),
                }
            )
    return records


def fetch_from_tally_http(
    tally_url: str,
    from_date: dt.date,
    to_date: dt.date,
    company_name: str = "",
) -> bytes:
    """Send documented XML-over-HTTP POST request to TallyPrime (default port 9000)."""
    company_tag = f"<SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>" if company_name else ""
    body = TALLY_TDL_REQUEST_TEMPLATE.format(
        company_tag=company_tag,
        from_date=from_date.strftime("%Y%m%d"),
        to_date=to_date.strftime("%Y%m%d"),
    )
    with httpx.Client(timeout=30) as client:
        resp = client.post(tally_url, content=body.encode("utf-8"), headers={"Content-Type": "text/xml"})
        resp.raise_for_status()
        return resp.content


def push_to_salesiq(
    cloud_url: str,
    api_key: str,
    records: list[dict[str, Any]],
    verify_ssl: bool = True,
) -> dict[str, Any]:
    """Push canonical sales records over HTTPS to SalesIQ /api/v1/ingest/sales."""
    endpoint = f"{cloud_url.rstrip('/')}/api/v1/ingest/sales"
    headers = {"X-API-Key": api_key, "Content-Type": "application/json"}
    with httpx.Client(timeout=30, verify=verify_ssl) as client:
        resp = client.post(endpoint, headers=headers, json={"records": records})
        resp.raise_for_status()
        return resp.json()


def run_once(args: argparse.Namespace) -> None:
    cursor_path = Path(args.cursor_file)
    to_date = dt.date.today()
    if cursor_path.exists():
        state = json.loads(cursor_path.read_text(encoding="utf-8"))
        from_date = dt.date.fromisoformat(state["last_date"]) - dt.timedelta(days=2)
    else:
        from_date = to_date - dt.timedelta(days=args.lookback_days)

    xml_bytes = fetch_from_tally_http(args.tally_url, from_date, to_date, args.company)
    records = extract_tally_sales_records(xml_bytes, default_store=args.default_store)
    if not records:
        print(f"No inventory sales vouchers found between {from_date} and {to_date}.")
        return
    result = push_to_salesiq(args.cloud_url, args.api_key, records, verify_ssl=not args.insecure)
    cursor_path.write_text(json.dumps({"last_date": to_date.isoformat()}), encoding="utf-8")
    print(f"Synced {len(records)} rows to SalesIQ:", result)


def main() -> None:
    parser = argparse.ArgumentParser(description="SalesIQ Local Tally Connector Agent")
    parser.add_argument("--tally-url", default=os.getenv("TALLY_URL", "http://localhost:9000"))
    parser.add_argument("--cloud-url", default=os.getenv("SALESIQ_URL", "https://localhost:8000"))
    parser.add_argument("--api-key", default=os.getenv("SALESIQ_API_KEY", ""))
    parser.add_argument("--company", default=os.getenv("TALLY_COMPANY", ""))
    parser.add_argument("--default-store", default="TALLY_MAIN")
    parser.add_argument("--lookback-days", type=int, default=90)
    parser.add_argument("--cursor-file", default="tally_agent_cursor.json")
    parser.add_argument("--interval-minutes", type=int, default=0)
    parser.add_argument("--insecure", action="store_true", help="Disable TLS verify (local dev only)")
    args = parser.parse_args()

    if not args.api_key:
        raise SystemExit("Provide --api-key or set SALESIQ_API_KEY.")

    if args.interval_minutes <= 0:
        run_once(args)
    else:
        while True:
            try:
                run_once(args)
            except Exception as exc:  # noqa: BLE001
                print("Tally sync error:", exc)
            time.sleep(args.interval_minutes * 60)


if __name__ == "__main__":
    main()
