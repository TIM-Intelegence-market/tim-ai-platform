"""Text and JSON report rendering."""

from __future__ import annotations

import json
from typing import Any

from .checks import FileResult, format_timestamp
from .intervals import format_interval
from .parser import Finding

_SOURCE_LABELS = {
    "given": "angegeben",
    "inferred": "erkannt",
    "unknown": "unbekannt",
}


def _finding_to_dict(finding: Finding) -> dict[str, Any]:
    data: dict[str, Any] = {
        "code": finding.code,
        "severity": finding.severity,
        "line": finding.line,
        "message": finding.message,
    }
    if finding.details:
        data["details"] = finding.details
    return data


def result_to_dict(result: FileResult) -> dict[str, Any]:
    return {
        "path": result.path,
        "interval_seconds": result.interval_seconds,
        "interval_source": result.interval_source,
        "rows_total": result.rows_total,
        "rows_valid": result.rows_valid,
        "rows_invalid": result.rows_invalid,
        "first_timestamp": (
            format_timestamp(result.first_timestamp)
            if result.first_timestamp is not None
            else None
        ),
        "last_timestamp": (
            format_timestamp(result.last_timestamp)
            if result.last_timestamp is not None
            else None
        ),
        "counts": result.counts,
        "findings": [_finding_to_dict(finding) for finding in result.findings],
        "ok": result.ok,
    }


def render_text(results: list[FileResult], max_examples: int = 10) -> str:
    blocks: list[str] = []
    for result in results:
        counts = result.counts
        errors = counts["error"]
        warnings = counts["warning"]
        lines = [
            f"Datei: {result.path}",
            (
                f"Zeilen: {result.rows_total} gelesen, "
                f"{result.rows_valid} gültig, "
                f"{result.rows_invalid} ungültig"
            ),
        ]
        label = _SOURCE_LABELS.get(
            result.interval_source, result.interval_source
        )
        lines.append(
            f"Intervall: {format_interval(result.interval_seconds)} ({label})"
        )
        if (
            result.first_timestamp is not None
            and result.last_timestamp is not None
        ):
            lines.append(
                f"Zeitraum: {format_timestamp(result.first_timestamp)} bis "
                f"{format_timestamp(result.last_timestamp)} (UTC)"
            )
        else:
            lines.append("Zeitraum: keine gültigen Zeilen")
        lines.append(f"Befunde: {errors} Fehler, {warnings} Warnungen")

        error_findings = [
            finding for finding in result.findings if finding.severity == "error"
        ]
        if error_findings:
            lines.append(f"FEHLER ({errors})")
            for finding in error_findings[:max_examples]:
                line_number = finding.line if finding.line is not None else 0
                lines.append(
                    f"  [{finding.code}] Zeile {line_number}: {finding.message}"
                )
            hidden = len(error_findings) - max_examples
            if hidden > 0:
                lines.append(f"  ... und {hidden} weitere")

        warning_findings = [
            finding
            for finding in result.findings
            if finding.severity == "warning"
        ]
        if warning_findings:
            lines.append(f"WARNUNGEN ({warnings})")
            for finding in warning_findings[:max_examples]:
                lines.append(f"  [{finding.code}] {finding.message}")
            hidden = len(warning_findings) - max_examples
            if hidden > 0:
                lines.append(f"  ... und {hidden} weitere")

        if result.has_error:
            lines.append("Ergebnis: FEHLER")
        elif result.has_warning:
            lines.append("Ergebnis: WARNUNGEN")
        else:
            lines.append("Ergebnis: OK")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render_json(results: list[FileResult]) -> str:
    payload = {"files": [result_to_dict(result) for result in results]}
    return json.dumps(payload, indent=2, ensure_ascii=False)
