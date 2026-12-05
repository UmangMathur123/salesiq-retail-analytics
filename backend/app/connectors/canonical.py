"""Canonical schema normalization, column auto-mapping, PII filtering, and data-quality reporting."""

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

# Fields ignored by default to protect customer privacy (Security & Privacy requirement)
PII_COLUMN_PATTERNS = re.compile(
    r"^(customer_?(name|email|phone)|first_?name|last_?name|full_?name|.*e_?mail.*|"
    r".*phone.*|.*mobile.*|.*address.*|street|zip|postal|ssn|tax_?id|pan|aadhaar|gstin|ip_address|dob)$",
    re.IGNORECASE,
)

CANONICAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "date": ("date", "order_date", "sale_date", "txn_date", "invoice_date", "day", "created_at", "dt"),
    "store_id": ("store_id", "store", "store_code", "branch", "branch_id", "warehouse", "location", "outlet"),
    "store_name": ("store_name", "branch_name", "warehouse_name", "outlet_name"),
    "item_id": ("item_id", "sku", "sku_id", "product_id", "item_code", "item", "variant_id", "part_no"),
    "item_name": ("item_name", "product_name", "sku_name", "description", "title", "name"),
    "category": ("category", "cat_id", "category_name", "dept_id", "department", "product_type"),
    "units": ("units", "qty", "quantity", "units_sold", "sold_qty", "volume", "demand", "sales_qty"),
    "price": ("price", "sell_price", "unit_price", "selling_price", "rate", "mrp"),
    "revenue": ("revenue", "sales_amount", "amount", "total", "gross_sales", "net_sales", "line_total"),
    "cost": ("cost", "unit_cost", "cogs", "purchase_price", "cost_price"),
    "stock_on_hand": ("stock_on_hand", "on_hand", "stock", "inventory", "available_qty", "closing_stock"),
    "open_orders": ("open_orders", "on_order", "in_transit", "po_qty"),
    "lead_time_days": ("lead_time_days", "lead_time", "supplier_lead_time"),
    "promotion": ("promotion", "promo", "event", "event_name", "is_promo", "discount_flag"),
}

MIN_RECOMMENDED_DAYS = 56  # Rule: 2 full 28-day seasonal cycles recommended for 28-day horizon
MIN_HARD_DAYS = 14


@dataclass
class QualityReport:
    row_count: int
    series_count: int
    date_min: str | None
    date_max: str | None
    days_span: int
    missing_values: dict[str, int]
    duplicate_rows: int
    negative_units: int
    date_gaps: int
    ignored_pii_columns: list[str]
    verdict: str  # Ready | Ready with warnings | Not enough data
    minimum_history_rule: str
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_count": self.row_count,
            "series_count": self.series_count,
            "date_min": self.date_min,
            "date_max": self.date_max,
            "days_span": self.days_span,
            "missing_values": self.missing_values,
            "duplicate_rows": self.duplicate_rows,
            "negative_units": self.negative_units,
            "date_gaps": self.date_gaps,
            "ignored_pii_columns": self.ignored_pii_columns,
            "verdict": self.verdict,
            "minimum_history_rule": self.minimum_history_rule,
            "warnings": self.warnings,
            "errors": self.errors,
        }


def suggest_column_mapping(columns: list[str]) -> dict[str, str]:
    """Auto-suggest canonical field -> source column matches."""
    normalized = {re.sub(r"[^a-z0-9]+", "_", c.strip().lower()).strip("_"): c for c in columns}
    mapping: dict[str, str] = {}
    for canonical, aliases in CANONICAL_SYNONYMS.items():
        for alias in aliases:
            if alias in normalized and canonical not in mapping:
                mapping[canonical] = normalized[alias]
                break
        if canonical not in mapping:
            for norm_col, orig_col in normalized.items():
                if any(alias in norm_col for alias in aliases):
                    mapping[canonical] = orig_col
                    break
    return mapping


def detect_date_format(values: list[Any]) -> str | None:
    """Detect the dominant date format from a list of sample string values."""
    candidates = [
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%Y/%m/%d",
        "%d-%m-%Y",
        "%m-%d-%Y",
        "%d %b %Y",
        "%Y-%m-%d %H:%M:%S",
    ]
    sample = [str(v).strip() for v in values if v is not None and str(v).strip()][:50]
    if not sample:
        return None
    best_fmt = None
    best_hits = 0
    for fmt in candidates:
        hits = 0
        for s in sample:
            try:
                dt.datetime.strptime(s[:19], fmt)
                hits += 1
            except ValueError:
                continue
        if hits > best_hits:
            best_hits = hits
            best_fmt = fmt
    return best_fmt if best_hits >= max(1, len(sample) // 2) else None


def detect_wide_date_columns(columns: list[str]) -> list[str]:
    """Return columns whose headers look like dates or M5 day tags (wide format)."""
    date_cols: list[str] = []
    for c in columns:
        cs = str(c).strip()
        if re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$", cs) or re.match(r"^\d{1,2}[-/]\d{1,2}[-/]\d{4}$", cs):
            date_cols.append(c)
    return date_cols


def convert_wide_to_long(df: pd.DataFrame, date_columns: list[str]) -> pd.DataFrame:
    """Melt a wide-format table (one column per date) into long format (date, units)."""
    id_vars = [c for c in df.columns if c not in date_columns]
    melted = df.melt(id_vars=id_vars, value_vars=date_columns, var_name="date", value_name="units")
    return melted


def filter_pii_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Strip personal customer columns by default and report which columns were ignored."""
    ignored = [c for c in df.columns if PII_COLUMN_PATTERNS.match(str(c).strip())]
    if not ignored:
        return df, []
    return df.drop(columns=ignored), ignored


def apply_mapping_to_canonical(
    raw_df: pd.DataFrame,
    mapping: dict[str, str],
    date_format: str | None = None,
    wide_format: bool = False,
) -> tuple[pd.DataFrame, list[str]]:
    """Transform arbitrary source DataFrame into SalesIQ's canonical sales table."""
    df, ignored_pii = filter_pii_columns(raw_df.copy())

    if wide_format:
        wide_cols = detect_wide_date_columns(list(df.columns))
        if wide_cols:
            df = convert_wide_to_long(df, wide_cols)
            mapping = {**mapping, "date": "date", "units": "units"}

    required = ("date", "item_id", "units")
    for req in required:
        if req not in mapping or mapping[req] not in df.columns:
            raise ValueError(f"Required canonical field '{req}' is not mapped to a valid source column.")

    out = pd.DataFrame()
    raw_dates = df[mapping["date"]]
    if date_format:
        parsed_dates = pd.to_datetime(raw_dates, format=date_format, errors="coerce")
        if parsed_dates.isna().all():
            parsed_dates = pd.to_datetime(raw_dates, errors="coerce")
    else:
        parsed_dates = pd.to_datetime(raw_dates, errors="coerce")
    out["date"] = parsed_dates.dt.date

    if "store_id" in mapping and mapping["store_id"] in df.columns:
        out["store_id"] = df[mapping["store_id"]].astype(str).str.strip()
    else:
        out["store_id"] = "DEFAULT_STORE"

    out["store_name"] = (
        df[mapping["store_name"]].astype(str).str.strip()
        if "store_name" in mapping and mapping["store_name"] in df.columns
        else out["store_id"]
    )
    out["item_id"] = df[mapping["item_id"]].astype(str).str.strip()
    out["item_name"] = (
        df[mapping["item_name"]].astype(str).str.strip()
        if "item_name" in mapping and mapping["item_name"] in df.columns
        else out["item_id"]
    )
    out["category"] = (
        df[mapping["category"]].astype(str).str.strip()
        if "category" in mapping and mapping["category"] in df.columns
        else "GENERAL"
    )
    out["units"] = pd.to_numeric(df[mapping["units"]], errors="coerce")

    for opt_num in ("price", "revenue", "cost", "stock_on_hand", "open_orders", "lead_time_days"):
        if opt_num in mapping and mapping[opt_num] in df.columns:
            out[opt_num] = pd.to_numeric(df[mapping[opt_num]], errors="coerce")
        else:
            out[opt_num] = np.nan

    if "promotion" in mapping and mapping["promotion"] in df.columns:
        out["promotion"] = df[mapping["promotion"]].where(df[mapping["promotion"]].notna(), None)
    else:
        out["promotion"] = None

    return out, ignored_pii


def compute_quality_report(canonical_df: pd.DataFrame, ignored_pii: list[str] | None = None) -> QualityReport:
    """Evaluate canonical sales table and emit clear Ready / Ready with warnings / Not enough data verdict."""
    ignored_pii = ignored_pii or []
    warnings: list[str] = []
    errors: list[str] = []

    row_count = int(len(canonical_df))
    missing_values = {
        col: int(canonical_df[col].isna().sum())
        for col in ("date", "store_id", "item_id", "units")
        if col in canonical_df.columns
    }
    negative_units = int((canonical_df["units"].dropna() < 0).sum()) if "units" in canonical_df else 0
    duplicate_rows = int(canonical_df.duplicated(subset=["date", "store_id", "item_id"]).sum())

    valid_dates = canonical_df["date"].dropna()
    if valid_dates.empty:
        date_min = None
        date_max = None
        days_span = 0
        date_gaps = 0
        errors.append("No valid dates found after applying the date format.")
    else:
        d_min = min(valid_dates)
        d_max = max(valid_dates)
        date_min = d_min.isoformat()
        date_max = d_max.isoformat()
        days_span = (d_max - d_min).days + 1
        unique_days = valid_dates.nunique()
        date_gaps = max(0, days_span - unique_days)

    series_count = int(canonical_df[["store_id", "item_id"]].dropna().drop_duplicates().shape[0])

    if row_count == 0:
        errors.append("Dataset contains zero rows.")
    if missing_values.get("date", 0) > 0:
        warnings.append(f"{missing_values['date']} rows have invalid or missing dates and will be skipped.")
    if missing_values.get("units", 0) > 0:
        warnings.append(f"{missing_values['units']} rows have missing unit values.")
    if duplicate_rows > 0:
        warnings.append(
            f"{duplicate_rows} duplicate (date, store_id, item_id) rows detected; duplicates will be aggregated."
        )
    if negative_units > 0:
        warnings.append(
            f"{negative_units} negative unit entries detected (possible returns); negative demand is clamped or excluded."
        )
    if date_gaps > 0:
        warnings.append(
            f"{date_gaps} calendar date gap(s) detected in range {date_min} to {date_max}; missing days default to 0 sales."
        )
    if ignored_pii:
        warnings.append(f"Ignored {len(ignored_pii)} personal data column(s) for privacy: {', '.join(ignored_pii)}.")

    rule_text = (
        f"Minimum {MIN_RECOMMENDED_DAYS} days (2 full 28-day seasonal cycles) recommended for 28-day forecasting; "
        f"hard minimum {MIN_HARD_DAYS} days."
    )

    if errors or days_span < MIN_HARD_DAYS or series_count == 0:
        verdict = "Not enough data"
        if days_span < MIN_HARD_DAYS:
            errors.append(
                f"Only {days_span} days of history available; at least {MIN_HARD_DAYS} days required ({MIN_RECOMMENDED_DAYS} recommended)."
            )
    elif days_span < MIN_RECOMMENDED_DAYS or warnings:
        verdict = "Ready with warnings"
        if days_span < MIN_RECOMMENDED_DAYS:
            warnings.append(
                f"History spans {days_span} days (< {MIN_RECOMMENDED_DAYS} recommended); seasonal accuracy may be reduced."
            )
    else:
        verdict = "Ready"

    return QualityReport(
        row_count=row_count,
        series_count=series_count,
        date_min=date_min,
        date_max=date_max,
        days_span=days_span,
        missing_values=missing_values,
        duplicate_rows=duplicate_rows,
        negative_units=negative_units,
        date_gaps=date_gaps,
        ignored_pii_columns=ignored_pii,
        verdict=verdict,
        minimum_history_rule=rule_text,
        warnings=warnings,
        errors=errors,
    )


def compute_dataframe_checksum(df: pd.DataFrame) -> str:
    """Stable SHA-256 checksum over canonical records."""
    csv_bytes = df.sort_values(list(df.columns)).to_csv(index=False).encode("utf-8")
    return hashlib.sha256(csv_bytes).hexdigest()
