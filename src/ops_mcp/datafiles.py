"""Read-only access to the recorded TIM data files (perpetual flow, Bybit flow, gamma zones, order book,
Bitunix, historical daily files). Nothing here records, converts or writes data: it lists what exists, says how
fresh and how complete it is, and returns bounded slices of the existing files.

Roots come from ``TIM_OPS_DATA_ROOTS="perp_flow=/abs/path;gamma=/abs/path"``. All path rules of ``FileArea`` apply
(descriptor-based access, no symlinks, no hard links, no secrets, no 2025 holdout by name AND by content, size caps); in addition gzip content is read with a cap on
the decompressed bytes so a packed file cannot exhaust memory.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from src.graph_mcp.redaction import redact_text
from src.ops_mcp import timecheck
from src.ops_mcp.filearea import HEAD_LINES, FileArea, _denied, bounded_lines
from src.ops_mcp.readers import SourceError

PLAUSIBLE_DAY = date(2000, 1, 1)
DAY = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
MAX_CATALOG_FILES = 5000
MAX_CATALOG_DEPTH = 3
MAX_LINES = 500
MAX_LINE_CHARS = 20_000
MAX_RETURN_BYTES = 512 * 1024
MAX_SCAN_BYTES = 512 * 1024 * 1024       # decompressed bytes scanned per call (a few seconds of gzip)
MAX_JSON_BYTES = 32 * 1024 * 1024        # a whole JSON document is loaded only up to this size
STALE_AFTER = timedelta(days=2)
FUTURE_SLACK = timedelta(minutes=5)       # a file modified later than this is a clock or time-stamp problem, never "fresh"
LINE_SUFFIXES = (".jsonl", ".csv", ".txt", ".log", ".ndjson")
JSON_SUFFIXES = (".json",)


def _kind(name: str) -> str | None:
    lowered = name.lower()
    base = lowered[:-3] if lowered.endswith(".gz") else lowered
    if base.endswith(JSON_SUFFIXES):
        return "json"
    if base.endswith(LINE_SUFFIXES):
        return "lines"
    return None


def _safe_json(value: Any, limit: int = MAX_RETURN_BYTES) -> tuple[Any, bool]:
    """(redacted value, fits). Strings that look like secrets are replaced; if that breaks the JSON the text is returned."""
    text = json.dumps(value, separators=(",", ":"), default=str)
    if len(text) > limit:
        return None, False
    cleaned = redact_text(text)
    try:
        return json.loads(cleaned), True
    except ValueError:
        return cleaned, True


def _day(name: str) -> date | None:
    match = DAY.search(name)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


class DataArea(FileArea):
    """Datasets = configured roots. The catalog is computed from the files, nothing is cached or stored."""

    def catalog(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        datasets = []
        for name in sorted(self.roots):
            try:
                datasets.append(self._summary(name, now))
            except SourceError as error:
                datasets.append({"dataset": name, "status": "FAIL", "problem": str(error)})
        worst = "NO_DATA" if not datasets else (
            "FAIL" if any(d["status"] == "FAIL" for d in datasets) else
            "PARTIAL" if any(d["status"] in ("PARTIAL", "NO_DATA") for d in datasets) else "PASS")
        return {"status": worst, "read_only_verified": True, "as_of": now.isoformat().replace("+00:00", "Z"),
                "datasets": datasets,
                "rules": "text/JSON/gzip files only, no 2025 holdout data, no secrets, no symbolic or hard links",
                "not_served": ["parquet", "zip archives", "binary files"]}

    def _summary(self, name: str, now: datetime) -> dict[str, Any]:
        root = self._root(name)
        files, total, newest, hidden, capped = [], 0, 0.0, 0, False
        bad_names: list[str] = []
        for current, dirs, names in os.walk(root, followlinks=False):
            here = Path(current)
            depth = len(here.relative_to(root).parts)
            dirs[:] = sorted(d for d in dirs if not (here / d).is_symlink() and not _denied((here / d).relative_to(root))
                             and self._allowed(name, (here / d).relative_to(root), is_dir=True))
            if depth >= MAX_CATALOG_DEPTH:
                dirs[:] = []
            for file_name in sorted(names):
                path = here / file_name
                rel = path.relative_to(root)
                info = path.lstat()
                if (_denied(rel) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1
                        or not self._allowed(name, rel, is_dir=False)):
                    hidden += 1
                    continue
                if len(files) >= MAX_CATALOG_FILES:
                    capped = True
                    break
                day = _day(file_name)
                if day is None and DAY.search(file_name):
                    bad_names.append(file_name)
                elif day is not None and (day < PLAUSIBLE_DAY or day > (now + timedelta(days=1)).date()):
                    bad_names.append(file_name)
                files.append((rel.as_posix(), info.st_size, info.st_mtime, day))
                total += info.st_size
                newest = max(newest, info.st_mtime)
            if capped:
                break
        if not files:
            return {"dataset": name, "status": "NO_DATA", "files": 0, "hidden_by_rules": hidden}
        days = sorted({d for *_, d in files if d})
        age = now.timestamp() - newest
        problems: list[str] = []
        if age < -FUTURE_SLACK.total_seconds():
            problems.append("newest file is dated in the future")
        if bad_names:
            problems.append(f"{len(bad_names)} file names carry an invalid or implausible date")
        checks = ["PASS" if 0 <= age <= STALE_AFTER.total_seconds() else "PARTIAL"]
        missing: list[str] = []
        coverage = "unknown"
        if days and len(days) >= 0.5 * len(files):
            coverage = "by_day_in_file_names"
            wanted = (days[-1] - days[0]).days + 1
            have = set(days)
            missing = [(days[0] + timedelta(n)).isoformat() for n in range(wanted) if (days[0] + timedelta(n)) not in have]
            checks.append("PARTIAL" if missing else "PASS")
        else:
            checks.append("PARTIAL")        # unknown coverage is never PASS
        if capped:
            checks.append("PARTIAL")
        status = "FAIL" if problems else "PASS" if set(checks) == {"PASS"} else "PARTIAL"
        out: dict[str, Any] = {"dataset": name, "status": status, "files": len(files), "bytes": total,
                               "newest_file_age_seconds": int(age), "newest_file_modified":
                               datetime.fromtimestamp(newest, UTC).isoformat().replace("+00:00", "Z"),
                               "stale": age > STALE_AFTER.total_seconds(), "hidden_by_rules": hidden,
                               "listing_capped": capped, "coverage": coverage, "sample_files": [f[0] for f in files[-5:]]}
        if problems:
            out["problems"] = problems
        if bad_names:
            out["invalid_name_samples"] = bad_names[:5]
        if coverage == "unknown":
            out["coverage_note"] = "no day in most file names: completeness cannot be judged, so this is never PASS"
        if days:
            out.update(first_day=days[0].isoformat(), last_day=days[-1].isoformat(), days_with_files=len(days),
                       missing_days=missing[:60], missing_days_count=len(missing))
        return out

    # ---- bounded reads -----------------------------------------------------
    def read_data(self, dataset: str, path: str, offset: int = 1, limit: int | None = None,
                  key: str | None = None) -> dict[str, Any]:
        with self.open_file(dataset, path) as (rel, handle, size):
            kind = _kind(rel.name)
            if kind is None:
                raise SourceError("file type not served (text, JSON and gzip of them only)")
            packed = rel.name.lower().endswith(".gz")
            stream = gzip.GzipFile(fileobj=handle) if packed else handle
            try:
                if kind == "lines":
                    result, head, served = self._lines(dataset, path, stream, packed, size, offset, limit)
                else:
                    result, head, served = self._json(dataset, path, stream, size, offset, limit, key)
            except (OSError, EOFError) as error:
                raise SourceError(f"file cannot be read: {type(error).__name__}") from None
        decision, reason = timecheck.verdict(rel.name, head, served, strict=True)
        if decision == "refuse":
            raise SourceError(f"refused: {reason}")
        if decision == "fail":
            return {"status": "FAIL", "read_only_verified": True, "dataset": dataset, "path": path, "problem": reason,
                    "returned_lines": 0, "note": "the slice is withheld: its timestamps cannot be trusted"}
        result["time_status"] = reason
        return result

    def _lines(self, dataset: str, path: str, handle: BinaryIO, packed: bool, size: int, offset: int,
               limit: int | None) -> tuple[dict[str, Any], timecheck.TimeEvidence, timecheck.TimeEvidence]:
        first = max(1, int(offset or 1))
        cap = max(1, min(int(limit or 100), MAX_LINES))
        rows: list[str] = []
        head, served = timecheck.TimeEvidence(), timecheck.TimeEvidence()
        columns: list[int] | None = None
        is_csv = re.search(r"\.csv(\.gz)?$", path.lower()) is not None
        scanned = used = number = 0
        stopped = None
        for raw, consumed, _cut in bounded_lines(handle, MAX_SCAN_BYTES, MAX_LINE_CHARS):
            number += 1
            scanned += consumed
            if b"\x00" in raw:
                raise SourceError("binary content refused")
            text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if is_csv and number == 1:
                columns = timecheck.csv_time_columns(text)
            elif number <= HEAD_LINES:
                timecheck.collect([text], head, columns)
            if number >= first:
                if not (is_csv and number == 1):
                    timecheck.collect([text], served, columns)
                used += len(text)
                rows.append(redact_text(text))
            if len(rows) >= cap or used >= MAX_RETURN_BYTES:
                stopped = "line or size cap reached"
                break
            if scanned >= MAX_SCAN_BYTES:
                stopped = "scan limit reached, ask for a smaller offset"
                break
        more = stopped is not None
        status = ("PARTIAL" if stopped and stopped.startswith("scan") else "PASS") if (rows or (stopped and stopped.startswith("scan"))) else "NO_DATA"
        out = {"status": status, "read_only_verified": True, "dataset": dataset, "path": path, "packed": packed,
               "file_bytes": size, "scanned_bytes": scanned, "first_line": first, "returned_lines": len(rows),
               "next_offset": first + len(rows) if more else None, "stopped_because": stopped, "lines": rows}
        return out, head, served

    def _json(self, dataset: str, path: str, handle: BinaryIO, size: int, offset: int, limit: int | None,
              key: str | None) -> tuple[dict[str, Any], timecheck.TimeEvidence, timecheck.TimeEvidence]:
        blob = handle.read(MAX_JSON_BYTES + 1)
        if len(blob) > MAX_JSON_BYTES:
            raise SourceError("JSON document too large to load; read it as lines if it is JSON Lines")
        try:
            doc = json.loads(blob)
        except ValueError:
            raise SourceError("not a single JSON document (try reading it as lines)") from None
        evidence = timecheck.collect_document(doc)      # the WHOLE document is judged, not only the part that is returned
        node: Any = doc
        for part in (key.split(".") if key else []):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                raise SourceError(f"key not found: {part}")
        out: dict[str, Any] = {"status": "PASS", "read_only_verified": True, "dataset": dataset, "path": path,
                               "file_bytes": size, "key": key or "", "type": type(node).__name__}
        if isinstance(node, dict):
            out["keys"] = {k: (f"list[{len(v)}]" if isinstance(v, list) else f"dict[{len(v)}]" if isinstance(v, dict) else type(v).__name__)
                           for k, v in list(node.items())[:200]}
            value, fits = _safe_json(node, MAX_RETURN_BYTES // 4)
            if fits:
                out["value"] = value
        elif isinstance(node, list):
            first = max(0, int(offset or 1) - 1)
            cap = max(1, min(int(limit or 100), MAX_LINES))
            part = node[first:first + cap]
            items, fits = _safe_json(part)
            out.update(length=len(node), first_index=first + 1, returned=len(part),
                       next_offset=first + cap + 1 if first + cap < len(node) else None, items=items)
            if not fits:
                out["status"] = "PARTIAL"
                out["problem"] = "slice larger than the size cap; ask for a smaller limit"
        else:
            out["value"] = node
        return out, evidence, evidence
