"""CSV decoding, header detection, row parsing and file-level format checks."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

MIN_TIMESTAMP = 0
MAX_TIMESTAMP = 4102444800  # 2100-01-01T00:00:00Z, inclusive
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

NUMERIC_FIELDS = ("open", "high", "low", "close", "volume")
PRICE_FIELDS = ("open", "high", "low", "close")

TIMESTAMP_ALIASES = {
    "zeit",
    "datum",
    "zeitstempel",
    "timestamp",
    "time",
    "datetime",
    "date",
    "date_time",
    "open_time",
    "open time",
    "opentime",
    "ts",
}
FIELD_ALIASES = {
    "timestamp": TIMESTAMP_ALIASES,
    "open": {"open", "o"},
    "high": {"high", "h"},
    "low": {"low", "l"},
    "close": {"close", "c"},
    "volume": {"volume", "vol", "v"},
}
ALL_ALIASES = set().union(*FIELD_ALIASES.values())

_EPOCH_UNITS = {10: 1, 13: 1_000, 16: 1_000_000, 19: 1_000_000_000}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$"
)
_NAIVE_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?$"
)


@dataclass
class Finding:
    code: str
    severity: str
    line: int | None
    message: str
    details: dict[str, Any] | None = None


@dataclass
class ParsedRow:
    line: int
    timestamp: int | None = None
    timestamp_finding: Finding | None = None
    values: dict[str, float | None] = field(default_factory=dict)
    numeric_findings: list[Finding] = field(default_factory=list)
    malformed: Finding | None = None


@dataclass
class ParseResult:
    path: str
    rows: list[ParsedRow] = field(default_factory=list)
    file_findings: list[Finding] = field(default_factory=list)
    header_detected: bool = False
    header_line: int | None = None


def normalize_cell(value: str) -> str:
    return value.strip().lstrip("\ufeff").strip().lower()


def parse_timestamp(
    raw: str, established_kind: tuple[str, int | None] | None = None
) -> tuple[int | None, tuple[str, int | None] | None, str | None]:
    """Return (epoch_seconds, kind, error_reason)."""
    text = raw.strip()
    if not text:
        return None, None, "Zeitstempel ist leer"

    if text.isdigit() and len(text) in _EPOCH_UNITS:
        digits = len(text)
        kind = ("epoch", digits)
        seconds = int(text) // _EPOCH_UNITS[digits]
        if not (MIN_TIMESTAMP <= seconds <= MAX_TIMESTAMP):
            return None, None, "Zeitstempel liegt außerhalb von 1970 bis 2100"
        if established_kind is not None and established_kind != kind:
            return None, None, "Zeitstempel weicht vom Zeitstempelformat der Datei ab"
        return seconds, kind, None

    if _DATE_RE.match(text):
        try:
            parsed_date = date.fromisoformat(text)
        except ValueError:
            return None, None, "Datum ist ungültig"
        seconds = (parsed_date - _EPOCH.date()).days * 86400
        if not (MIN_TIMESTAMP <= seconds <= MAX_TIMESTAMP):
            return None, None, "Zeitstempel liegt außerhalb von 1970 bis 2100"
        kind = ("iso", None)
        if established_kind is not None and established_kind != kind:
            return None, None, "Zeitstempel weicht vom Zeitstempelformat der Datei ab"
        return seconds, kind, None

    match = _DATETIME_RE.match(text)
    if match:
        date_part, time_part, fraction, offset = match.groups()
        if fraction is not None and int(fraction) != 0:
            return None, None, "Bruchteile von Sekunden werden nicht unterstützt"
        iso_text = f"{date_part}T{time_part}"
        if fraction is not None:
            iso_text += "." + fraction
        iso_text += "+00:00" if offset == "Z" else offset
        try:
            parsed = datetime.fromisoformat(iso_text)
        except ValueError:
            return None, None, "Zeitstempel ist ungültig"
        if parsed.tzinfo is None:
            return None, None, "Zeitstempel ohne Zeitzone"
        utc_dt = parsed.astimezone(timezone.utc)
        seconds = int((utc_dt - _EPOCH).total_seconds())
        if not (MIN_TIMESTAMP <= seconds <= MAX_TIMESTAMP):
            return None, None, "Zeitstempel liegt außerhalb von 1970 bis 2100"
        kind = ("iso", None)
        if established_kind is not None and established_kind != kind:
            return None, None, "Zeitstempel weicht vom Zeitstempelformat der Datei ab"
        return seconds, kind, None

    if _NAIVE_DATETIME_RE.match(text):
        return None, None, "Zeitstempel ohne Zeitzone"

    return None, None, "Zeitstempel ist nicht parsebar"


def parse_number_field(
    raw: str, field_name: str, line: int
) -> tuple[float | None, Finding | None]:
    text = raw.strip()
    if not text:
        return None, Finding(
            code="missing_value",
            severity="error",
            line=line,
            message=f"Feld '{field_name}' fehlt",
            details={"field": field_name},
        )
    try:
        value = float(text)
    except ValueError:
        return None, Finding(
            code="invalid_number",
            severity="error",
            line=line,
            message=f"Feld '{field_name}' ist keine gültige Zahl",
            details={"field": field_name},
        )
    if not math.isfinite(value):
        return None, Finding(
            code="invalid_number",
            severity="error",
            line=line,
            message=f"Feld '{field_name}' ist keine endliche Zahl",
            details={"field": field_name},
        )
    return value, None


def _is_blank_line(line: str) -> bool:
    return line.replace("\ufeff", "").strip() == ""


def _decode_rows(text: str, delimiter: str) -> list[tuple[int, list[str]]]:
    result: list[tuple[int, list[str]]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if _is_blank_line(line):
            continue
        try:
            cells = next(csv.reader([line], delimiter=delimiter))
        except csv.Error:
            cells = [line]
        result.append((line_no, cells))
    return result


def _empty_file(path: str) -> ParseResult:
    return ParseResult(
        path=path,
        file_findings=[
            Finding(
                code="empty_file",
                severity="error",
                line=None,
                message="Datei ist leer oder enthält keine Datenzeilen",
            )
        ],
    )


def _schema_error(path: str, line: int | None, message: str) -> ParseResult:
    return ParseResult(
        path=path,
        file_findings=[
            Finding(
                code="schema_error",
                severity="error",
                line=line,
                message=message,
            )
        ],
    )


def parse_bytes(path: str, data: bytes, delimiter: str = ",") -> ParseResult:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _schema_error(
            path, None, "Datei ist nicht gültiges UTF-8"
        )

    non_empty = _decode_rows(text, delimiter)
    if not non_empty:
        return _empty_file(path)

    first_line, first_cells = non_empty[0]
    normalized = [normalize_cell(cell) for cell in first_cells]
    has_header = any(cell in ALL_ALIASES for cell in normalized)

    if has_header:
        if len(non_empty) == 1:
            return _empty_file(path)
        header_len = len(first_cells)
        column_index: dict[str, int] = {}
        for idx, cell in enumerate(normalized):
            for canonical, aliases in FIELD_ALIASES.items():
                if canonical not in column_index and cell in aliases:
                    column_index[canonical] = idx
        missing = [
            canonical
            for canonical in ("timestamp",) + NUMERIC_FIELDS
            if canonical not in column_index
        ]
        if missing:
            return _schema_error(
                path,
                first_line,
                "Pflichtspalte(n) fehlen: " + ", ".join(missing),
            )
        data_rows = non_empty[1:]
        timestamp_index = column_index["timestamp"]
        numeric_indices = {
            name: column_index[name] for name in NUMERIC_FIELDS
        }
        expected_fields = header_len
    else:
        if len(first_cells) < 6:
            return _schema_error(
                path,
                first_line,
                f"Zeile hat nur {len(first_cells)} Spalten (mindestens 6 erwartet)",
            )
        data_rows = non_empty
        timestamp_index = 0
        numeric_indices = {
            "open": 1,
            "high": 2,
            "low": 3,
            "close": 4,
            "volume": 5,
        }
        expected_fields = None

    if not data_rows:
        return _empty_file(path)

    parsed = ParseResult(
        path=path,
        header_detected=has_header,
        header_line=first_line if has_header else None,
    )
    established_kind: tuple[str, int | None] | None = None

    for line_no, cells in data_rows:
        if expected_fields is not None and len(cells) != expected_fields:
            finding = Finding(
                code="malformed_row",
                severity="error",
                line=line_no,
                message=(
                    f"Zeile hat {len(cells)} Felder, erwartet werden "
                    f"{expected_fields}"
                ),
            )
            parsed.rows.append(ParsedRow(line=line_no, malformed=finding))
            continue
        if expected_fields is None and len(cells) < 6:
            finding = Finding(
                code="malformed_row",
                severity="error",
                line=line_no,
                message=(
                    f"Zeile hat {len(cells)} Felder, mindestens 6 erwartet"
                ),
            )
            parsed.rows.append(ParsedRow(line=line_no, malformed=finding))
            continue

        row = ParsedRow(line=line_no)
        ts_raw = cells[timestamp_index].strip()
        ts_value, kind, reason = parse_timestamp(ts_raw, established_kind)
        if ts_value is None:
            row.timestamp_finding = Finding(
                code="invalid_timestamp",
                severity="error",
                line=line_no,
                message=f"Ungültiger Zeitstempel: {reason}",
            )
        else:
            row.timestamp = ts_value
            if established_kind is None:
                established_kind = kind

        for name in NUMERIC_FIELDS:
            raw_value = cells[numeric_indices[name]]
            value, issue = parse_number_field(raw_value, name, line_no)
            row.values[name] = value
            if issue is not None:
                row.numeric_findings.append(issue)

        parsed.rows.append(row)

    return parsed


def parse_file(path: str, delimiter: str = ",") -> ParseResult:
    with open(path, "rb") as handle:
        data = handle.read()
    return parse_bytes(path, data, delimiter)
