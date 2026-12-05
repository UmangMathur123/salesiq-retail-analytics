"""Phase 1 File Upload Connector (CSV and Excel .xlsx) with virus-safe handling and auto-detection."""

import csv
import datetime as dt
import hashlib
import io
import re
import uuid
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from app.connectors.base import (
    ConnectionTestResult,
    Connector,
    ConnectorCapabilities,
    FetchResult,
    SchemaDiscoveryResult,
)
from app.connectors.canonical import (
    detect_date_format,
    detect_wide_date_columns,
    suggest_column_mapping,
)
from app.connectors.registry import register_connector
from app.core.config import get_settings


class UnsafeOrMalformedFileError(ValueError):
    """Raised when an uploaded file fails type, size, or safety checks."""


def sanitize_display_filename(name: str) -> str:
    """Keep only safe basename characters for display; never used as storage path."""
    base = Path(name or "upload.csv").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:120] or "upload.csv"


def _detect_csv_encoding_and_delimiter(raw_bytes: bytes) -> tuple[str, str]:
    if b"\x00" in raw_bytes[:4096]:
        raise UnsafeOrMalformedFileError(
            "This file appears to be binary or corrupted rather than a valid CSV text file."
        )
    text = None
    used_enc = "utf-8"
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise UnsafeOrMalformedFileError("Unable to decode CSV text encoding (use UTF-8 or Latin-1).")

    sample = "\n".join(text.splitlines()[:25])
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts.items(), key=lambda kv: kv[1])
        delimiter = best[0] if best[1] > 0 else ","
    return used_enc, delimiter


def read_uploaded_dataframe(
    file_path: Path,
    file_type: str,
    encoding: str | None = None,
    delimiter: str | None = None,
) -> tuple[pd.DataFrame, str, str | None]:
    """Safely parse a stored CSV or XLSX file without executing formulas or macros."""
    if file_type == "csv":
        raw_bytes = file_path.read_bytes()
        enc, delim = _detect_csv_encoding_and_delimiter(raw_bytes)
        enc = encoding or enc
        delim = delimiter or delim
        try:
            df = pd.read_csv(io.BytesIO(raw_bytes), encoding=enc, sep=delim, dtype=str, keep_default_na=True)
        except Exception as exc:  # noqa: BLE001
            raise UnsafeOrMalformedFileError(
                "Could not parse CSV rows. Check that quotes and delimiters are balanced."
            ) from exc
        return df, enc, delim

    if file_type == "xlsx":
        header = file_path.read_bytes()[:4]
        if header != b"PK\x03\x04":
            raise UnsafeOrMalformedFileError("File does not appear to be a valid Excel (.xlsx) workbook.")
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            first_row = next(rows_iter, None)
            if first_row is None:
                wb.close()
                raise UnsafeOrMalformedFileError("The Excel workbook's active sheet is empty.")
            headers = [str(c).strip() if c is not None else f"col_{idx}" for idx, c in enumerate(first_row)]
            data = [list(r) for r in rows_iter]
            wb.close()
            df = pd.DataFrame(data, columns=headers)
        except UnsafeOrMalformedFileError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise UnsafeOrMalformedFileError(
                "Could not read the Excel (.xlsx) file. Ensure it is not password-protected or corrupted."
            ) from exc
        return df, "binary-xlsx", None

    if file_type == "xml":
        from app.connectors.business_apps import parse_tally_xml_bytes

        raw_bytes = file_path.read_bytes()
        try:
            df = parse_tally_xml_bytes(raw_bytes)
        except Exception as exc:  # noqa: BLE001
            raise UnsafeOrMalformedFileError(
                "Could not parse Tally XML export. Verify the file was exported cleanly from Tally."
            ) from exc
        if df.empty:
            raise UnsafeOrMalformedFileError(
                "Tally XML export contained no inventory sales vouchers (<ALLINVENTORYENTRIES.LIST>)."
            )
        return df, "utf-8", None

    raise UnsafeOrMalformedFileError("Unsupported file type. Upload a .csv, .xlsx, or Tally .xml file.")


def store_and_inspect_upload(
    *,
    workspace_id: str,
    original_filename: str,
    content: bytes,
) -> dict[str, Any]:
    """Validate size/type, write safely under UUID path, and return 20-row preview + detections."""
    settings = get_settings()
    if not content:
        raise UnsafeOrMalformedFileError("Uploaded file is empty.")
    if len(content) > settings.max_upload_bytes:
        limit_mb = settings.max_upload_bytes / (1024 * 1024)
        raise UnsafeOrMalformedFileError(f"File exceeds the {limit_mb:.0f} MB upload limit.")

    ext = Path(original_filename or "").suffix.lower().lstrip(".")
    if ext not in ("csv", "xlsx", "xml"):
        raise UnsafeOrMalformedFileError("Only .csv, .xlsx, and Tally .xml files are supported.")

    upload_id = str(uuid.uuid4())
    dest_dir = settings.uploads_path / workspace_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored_path = dest_dir / f"{upload_id}.{ext}"
    stored_path.write_bytes(content)

    try:
        df, enc, delim = read_uploaded_dataframe(stored_path, ext)
    except Exception:
        stored_path.unlink(missing_ok=True)
        raise

    if df.empty or len(df.columns) == 0:
        stored_path.unlink(missing_ok=True)
        raise UnsafeOrMalformedFileError("The uploaded file has no data rows.")

    columns = [str(c) for c in df.columns]
    wide_cols = detect_wide_date_columns(columns)
    is_wide = len(wide_cols) >= 3

    mapping_guess = suggest_column_mapping(columns)
    detected_date_fmt = None
    if is_wide:
        detected_date_fmt = detect_date_format(wide_cols[:20])
    elif "date" in mapping_guess and mapping_guess["date"] in df.columns:
        detected_date_fmt = detect_date_format(df[mapping_guess["date"]].head(30).tolist())

    preview_df = df.head(20).fillna("")
    preview_rows = [
        {str(k): (v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else str(v)) for k, v in row.items()}
        for row in preview_df.to_dict(orient="records")
    ]
    sha256 = hashlib.sha256(content).hexdigest()

    return {
        "upload_id": upload_id,
        "stored_path": str(stored_path),
        "sanitized_name": sanitize_display_filename(original_filename),
        "file_type": ext,
        "size_bytes": len(content),
        "sha256": sha256,
        "detected_encoding": enc,
        "detected_delimiter": delim,
        "detected_date_format": detected_date_fmt,
        "is_wide_format": is_wide,
        "wide_date_columns": wide_cols,
        "row_count": int(len(df)),
        "columns": columns,
        "suggested_mapping": mapping_guess,
        "preview": preview_rows,
    }


@register_connector
class FileUploadConnector(Connector):
    """Plugin connector for uploaded CSV and Excel (.xlsx) files."""

    capabilities = ConnectorCapabilities(
        source_type="file_upload",
        display_name="CSV / Excel File Upload",
        group="Files",
        supports_incremental=False,
        supports_live=False,
        description="Upload CSV or Excel (.xlsx) sales exports with auto-detected format and mapping.",
    )

    def test_connection(self) -> ConnectionTestResult:
        path = Path(self.config.get("stored_path", ""))
        if not path.exists():
            return ConnectionTestResult(
                ok=False,
                message="Uploaded file was not found. Please upload the file again.",
            )
        return ConnectionTestResult(ok=True, message="Uploaded file is accessible and ready.")

    def discover_schema(self) -> SchemaDiscoveryResult:
        path = Path(self.config["stored_path"])
        ftype = self.config["file_type"]
        df, _, _ = read_uploaded_dataframe(
            path,
            ftype,
            encoding=self.config.get("encoding"),
            delimiter=self.config.get("delimiter"),
        )
        cols = [{"name": str(c), "type": "string"} for c in df.columns]
        sample = df.head(20).fillna("").to_dict(orient="records")
        return SchemaDiscoveryResult(
            entities=[{"name": self.config.get("sanitized_name", "file"), "columns": cols}],
            suggested_mapping=suggest_column_mapping([str(c) for c in df.columns]),
            sample_rows=sample,
        )

    def fetch(self, since: str | None = None) -> FetchResult:
        path = Path(self.config["stored_path"])
        ftype = self.config["file_type"]
        df, _, _ = read_uploaded_dataframe(
            path,
            ftype,
            encoding=self.config.get("encoding"),
            delimiter=self.config.get("delimiter"),
        )
        return FetchResult(sales_df=df)
