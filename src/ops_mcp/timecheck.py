"""Time evidence inside data files: the 2025 holdout must be recognised by CONTENT, not only by file names.

Rules (default deny):
* a data file is served only when EVERY returned row carries a recognisable, valid timestamp outside 2025 (a day in the file
  name is no substitute for the rows' own time);
* any row inside 2025-01-01 .. 2026-01-01 refuses the whole slice;
* an unreadable or implausible timestamp (before 2000 or more than a day in the future) makes the slice FAIL, never PASS;
* a file without a day in its name needs recognisable timestamps in its first rows AND in the returned slice, none inside the holdout.

Recognised: JSON keys that name a time (``t``, ``ts``, ``time``, ``as_of``, ``recv_ms``, ``trade_time`` ...) holding an epoch in
seconds/milliseconds or an ISO string; for CSV the columns whose header names a time, for other text ISO dates only.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Iterable

HOLDOUT_START = datetime(2025, 1, 1, tzinfo=UTC)
HOLDOUT_END = datetime(2026, 1, 1, tzinfo=UTC)
PLAUSIBLE_FROM = datetime(2000, 1, 1, tzinfo=UTC)
TIME_KEYS = {"t", "ts", "time", "timestamp", "as_of", "at", "at_ms", "recv_ms", "from_ms", "to_ms", "updated_ms",
             "updated_at", "trade_time", "open_time", "close_time", "observed_at", "created_at", "closed_at", "day",
             "date", "datetime", "last_recv_ms", "start", "end", "event_time"}
EXACT_KEYS = {"E", "T"}                        # Binance event time / trade time in milliseconds (case matters)
AMBIGUOUS = {"t", "ts", "at", "time"}          # can also hold ids or labels: an implausible value is skipped, not counted as invalid
ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?")
MAX_WALK_NODES = 20_000


@dataclass
class TimeEvidence:
    times: list[datetime] = field(default_factory=list)
    invalid: int = 0
    untimed: int = 0          # non-empty rows that carry no recognisable time at all

    def add(self, moment: datetime | None) -> None:
        if moment is None:
            self.invalid += 1
        else:
            self.times.append(moment)

    @property
    def in_holdout(self) -> bool:
        return any(HOLDOUT_START <= t < HOLDOUT_END for t in self.times)


def _epoch(value: float) -> datetime | None:
    for divisor in (1.0, 1000.0, 1_000_000.0):
        try:
            moment = datetime.fromtimestamp(value / divisor, UTC)
        except (OverflowError, OSError, ValueError):
            continue
        if PLAUSIBLE_FROM <= moment <= datetime.now(UTC) + timedelta(days=1):
            return moment
    return None


def _iso(text: str) -> datetime | None:
    match = ISO.search(text)
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        moment = datetime(year, month, day, int(match.group(4) or 0), int(match.group(5) or 0),
                          int(match.group(6) or 0), tzinfo=UTC)
    except ValueError:
        return None
    return moment if PLAUSIBLE_FROM <= moment <= datetime.now(UTC) + timedelta(days=1) else None


def _walk(node: Any, evidence: TimeEvidence, budget: list[int]) -> None:
    budget[0] -= 1
    if budget[0] < 0:
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and (key in EXACT_KEYS or key.lower() in TIME_KEYS):
                if isinstance(value, bool):
                    continue
                moment: datetime | None
                if isinstance(value, (int, float)):
                    moment = _epoch(float(value))
                elif isinstance(value, str):
                    moment = _iso(value)
                else:
                    _walk(value, evidence, budget)
                    continue
                if moment is None and key.lower() in AMBIGUOUS:
                    continue
                evidence.add(moment)
                continue
            _walk(value, evidence, budget)
    elif isinstance(node, list):
        for item in node:
            _walk(item, evidence, budget)


def csv_time_columns(header: str) -> list[int]:
    """Indexes of the CSV columns whose NAME says they hold a time (numbers elsewhere are prices, sizes, ids)."""
    names = [c.strip().strip('"').lower() for c in header.split(",")]
    return [i for i, n in enumerate(names) if n in TIME_KEYS or n.endswith(("_ms", "_time", "_at", "_ts", "_date"))]


def collect(lines: Iterable[str], evidence: TimeEvidence | None = None, time_columns: list[int] | None = None) -> TimeEvidence:
    """Time evidence from text lines. JSON Lines: by key name. CSV: named time columns (``time_columns``) plus ISO dates.
    Other text: ISO dates only (a bare 13-digit number elsewhere is as likely a price or size as a time)."""
    evidence = evidence or TimeEvidence()
    for line in lines:
        text = line.strip()
        if not text:
            continue
        before = (len(evidence.times), evidence.invalid)
        parsed: Any = None
        if text[0] in "{[":
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
        if parsed is not None:
            _walk(parsed, evidence, [MAX_WALK_NODES])
            if (len(evidence.times), evidence.invalid) == before:
                evidence.untimed += 1
            continue
        for match in ISO.finditer(text):
            evidence.add(_iso(match.group(0)))
        if time_columns:
            cells = text.split(",")
            for index in time_columns:
                if index < len(cells) and cells[index].strip().strip('"'):
                    cell = cells[index].strip().strip('"')
                    if cell.replace(".", "", 1).isdigit():
                        evidence.add(_epoch(float(cell)))
        if (len(evidence.times), evidence.invalid) == before:
            evidence.untimed += 1
    return evidence


def collect_document(doc: Any) -> TimeEvidence:
    evidence = TimeEvidence()
    _walk(doc, evidence, [MAX_WALK_NODES])
    if not evidence.times and not evidence.invalid:
        evidence.untimed = 1
    return evidence


def name_day(name: str) -> date | None:
    match = ISO.search(name)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def verdict(name: str, head: TimeEvidence, served: TimeEvidence, strict: bool = True) -> tuple[str, str]:
    """('ok'|'refuse'|'fail', reason). ``head`` = first rows of the file, ``served`` = rows that would be returned.

    ``strict=False`` (configuration-like JSON in a code root) only refuses rows inside the holdout; everything
    else about the time status is not required there."""
    both = TimeEvidence(head.times + served.times, head.invalid + served.invalid, head.untimed + served.untimed)
    if both.in_holdout:
        return "refuse", "rows inside the 2025 holdout"
    if not strict:
        return "ok", "no holdout rows in the served slice"
    if both.invalid:
        return "fail", f"{both.invalid} unreadable or implausible timestamps"
    if not served.times and not served.untimed:
        return "ok", "no rows are returned"
    if served.untimed:
        # default deny: a day in the file name does not vouch for rows that carry no time of their own
        return "refuse", f"{served.untimed} returned rows carry no recognisable timestamp: refused by default"
    day = name_day(name)
    if day is not None and served.times:
        return "ok", f"every returned row is timed and none is inside the holdout (file name day {day.isoformat()})"
    if not head.times or not served.times:
        return "refuse", "time status unknown (no day in the name and no recognisable timestamps): refused by default"
    return "ok", "timestamps in the first rows and in the slice, none inside the 2025 holdout"
