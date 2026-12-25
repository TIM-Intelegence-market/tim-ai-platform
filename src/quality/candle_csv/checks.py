"""Finding model, row-level checks and file analysis orchestration."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from .intervals import WEEK_SECONDS, Interval, infer_interval, is_on_grid
from .parser import PRICE_FIELDS, Finding, ParseResult, ParsedRow


def format_timestamp(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


@dataclass
class FileResult:
    path: str
    findings: list[Finding]
    interval_seconds: int | None
    interval_source: str
    rows_total: int
    rows_valid: int
    rows_invalid: int
    first_timestamp: int | None
    last_timestamp: int | None

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def counts(self) -> dict:
        by_code = Counter(finding.code for finding in self.findings)
        errors = sum(1 for f in self.findings if f.severity == "error")
        warnings = sum(1 for f in self.findings if f.severity == "warning")
        return {
            "error": errors,
            "warning": warnings,
            "by_code": dict(sorted(by_code.items())),
        }

    @property
    def has_error(self) -> bool:
        return any(f.severity == "error" for f in self.findings)

    @property
    def has_warning(self) -> bool:
        return any(f.severity == "warning" for f in self.findings)


def _row_findings(
    row: ParsedRow,
) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(row.numeric_findings)

    values = row.values
    for name in PRICE_FIELDS:
        value = values.get(name)
        if value is not None and value <= 0:
            findings.append(
                Finding(
                    code="non_positive_price",
                    severity="error",
                    line=row.line,
                    message=f"Preis für '{name}' ist nicht positiv",
                    details={"field": name},
                )
            )

    open_ = values.get("open")
    high = values.get("high")
    low = values.get("low")
    close = values.get("close")
    violated = False
    if high is not None and open_ is not None and high < open_:
        violated = True
    if high is not None and close is not None and high < close:
        violated = True
    if high is not None and low is not None and high < low:
        violated = True
    if low is not None and open_ is not None and low > open_:
        violated = True
    if low is not None and close is not None and low > close:
        violated = True
    if low is not None and high is not None and low > high:
        violated = True
    if violated:
        findings.append(
            Finding(
                code="invalid_ohlc",
                severity="error",
                line=row.line,
                message="OHLC-Werte sind inkonsistent",
            )
        )

    volume = values.get("volume")
    if volume is not None and volume < 0:
        findings.append(
            Finding(
                code="negative_volume",
                severity="error",
                line=row.line,
                message="Volumen ist negativ",
            )
        )
    return findings


def analyze(
    parse_result: ParseResult, explicit_interval: Interval | None = None
) -> FileResult:
    if parse_result.file_findings:
        interval_seconds = (
            explicit_interval.seconds if explicit_interval is not None else None
        )
        source = "given" if explicit_interval is not None else "unknown"
        return FileResult(
            path=parse_result.path,
            findings=list(parse_result.file_findings),
            interval_seconds=interval_seconds,
            interval_source=source,
            rows_total=0,
            rows_valid=0,
            rows_invalid=0,
            first_timestamp=None,
            last_timestamp=None,
        )

    rows = parse_result.rows
    valid_timestamps = [
        row.timestamp for row in rows if row.timestamp is not None
    ]
    unique_sorted = sorted(set(valid_timestamps))

    unknown_finding: Finding | None = None
    if explicit_interval is not None:
        interval_seconds: int | None = explicit_interval.seconds
        interval_source = "given"
        weekly = explicit_interval.unit == "w"
    else:
        inferred = infer_interval(valid_timestamps)
        monthly = inferred is not None and 28 * 86400 <= inferred <= 31 * 86400 and inferred != 4 * WEEK_SECONDS
        if inferred is None or monthly:
            interval_seconds = None
            interval_source = "unknown"
            weekly = False
            unknown_finding = Finding(
                code="interval_unknown",
                severity="warning",
                line=None,
                message="Monatskerzen: Raster und Lücken werden nicht geprüft" if monthly else (
                    "Intervall konnte nicht erkannt werden "
                    "(weniger als zwei gültige Zeitstempel)"
                ),
            )
        else:
            interval_seconds = inferred
            interval_source = "inferred"
            weekly = inferred % WEEK_SECONDS == 0

    findings: list[Finding] = []
    seen: dict[int, int] = {}
    previous_timestamp: int | None = None

    for row in rows:
        if row.malformed is not None:
            findings.append(row.malformed)
            continue

        row_findings: list[Finding] = []
        if row.timestamp_finding is not None:
            row_findings.append(row.timestamp_finding)

        timestamp = row.timestamp
        if timestamp is not None:
            if interval_seconds is not None and not is_on_grid(
                timestamp, interval_seconds, weekly
            ):
                row_findings.append(
                    Finding(
                        code="timestamp_off_grid",
                        severity="error",
                        line=row.line,
                        message=(
                            f"Zeitstempel {format_timestamp(timestamp)} liegt "
                            "nicht auf dem Intervallraster"
                        ),
                    )
                )
            if timestamp in seen:
                first_line = seen[timestamp]
                row_findings.append(
                    Finding(
                        code="duplicate_timestamp",
                        severity="error",
                        line=row.line,
                        message=(
                            f"Doppelter Zeitstempel (zuerst in Zeile {first_line})"
                        ),
                        details={"first_line": first_line},
                    )
                )
            else:
                seen[timestamp] = row.line
            if previous_timestamp is not None and timestamp < previous_timestamp:
                row_findings.append(
                    Finding(
                        code="out_of_order",
                        severity="error",
                        line=row.line,
                        message=(
                            "Zeitstempel liegt vor dem vorherigen Zeitstempel"
                        ),
                    )
                )
            previous_timestamp = timestamp

        row_findings.extend(_row_findings(row))
        findings.extend(row_findings)

    if interval_seconds is not None:
        # Stamps beside the grid are reported above and must not hide a missing candle. Only when most of the file sits
        # beside the grid (e.g. days that start at 16:00) are the raw distances used.
        on_grid = [ts for ts in unique_sorted if is_on_grid(ts, interval_seconds, weekly)]
        stamps = on_grid if 2 * len(on_grid) > len(unique_sorted) else unique_sorted
        for previous, current in zip(stamps, stamps[1:]):
            difference = current - previous
            if difference > interval_seconds:
                missing = difference // interval_seconds - 1
                if missing < 1:
                    continue
                first_missing = previous + interval_seconds
                last_missing = current - interval_seconds
                findings.append(
                    Finding(
                        code="gap",
                        severity="warning",
                        line=None,
                        message=(
                            f"Lücke: {missing} fehlende Kerze(n) von "
                            f"{format_timestamp(first_missing)} bis "
                            f"{format_timestamp(last_missing)}"
                        ),
                        details={
                            "first_missing": format_timestamp(first_missing),
                            "last_missing": format_timestamp(last_missing),
                            "missing_bars": missing,
                        },
                    )
                )

    if unknown_finding is not None:
        findings.append(unknown_finding)

    lines_with_findings = {
        finding.line for finding in findings if finding.line is not None
    }
    rows_invalid = sum(1 for row in rows if row.line in lines_with_findings)
    rows_total = len(rows)
    rows_valid = rows_total - rows_invalid

    first_timestamp = unique_sorted[0] if unique_sorted else None
    last_timestamp = unique_sorted[-1] if unique_sorted else None

    return FileResult(
        path=parse_result.path,
        findings=findings,
        interval_seconds=interval_seconds,
        interval_source=interval_source,
        rows_total=rows_total,
        rows_valid=rows_valid,
        rows_invalid=rows_invalid,
        first_timestamp=first_timestamp,
        last_timestamp=last_timestamp,
    )
