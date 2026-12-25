"""Deterministic synthetic CSV builders for tests."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

from src.quality.candle_csv.checks import FileResult, analyze
from src.quality.candle_csv.intervals import Interval
from src.quality.candle_csv.parser import parse_bytes

BASE_TS = 1767225600  # 2026-01-01T00:00:00Z
COLUMNS = ("timestamp", "open", "high", "low", "close", "volume")


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def candle(
    ts: int,
    *,
    open: object = 100.0,
    high: object = 105.0,
    low: object = 95.0,
    close: object = 101.0,
    volume: object = 1000.0,
    timestamp: object | None = None,
) -> dict[str, object]:
    return {
        "timestamp": iso(ts) if timestamp is None else timestamp,
        "open": open,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def valid_rows(
    count: int, start: int = BASE_TS, step: int = 3600
) -> list[dict[str, object]]:
    return [candle(start + i * step) for i in range(count)]


def make_csv(
    rows: list[object],
    *,
    header: bool = True,
    columns: tuple[str, ...] = COLUMNS,
    delimiter: str = ",",
) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    if header:
        writer.writerow(columns)
    for row in rows:
        if isinstance(row, dict):
            writer.writerow([row.get(column, "") for column in columns])
        else:
            writer.writerow(row)
    return buffer.getvalue()


def analyze_text(
    text: str,
    *,
    path: str = "test.csv",
    delimiter: str = ",",
    interval: Interval | None = None,
) -> FileResult:
    parse_result = parse_bytes(path, text.encode("utf-8"), delimiter)
    return analyze(parse_result, interval)


def codes(result: FileResult) -> list[str]:
    return [finding.code for finding in result.findings]


def findings_by_code(result: FileResult, code: str):
    return [finding for finding in result.findings if finding.code == code]
