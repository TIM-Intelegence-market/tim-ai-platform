"""Interval parsing, inference and grid alignment."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

_UNIT_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}
_INTERVAL_RE = re.compile(r"^([1-9][0-9]*)([smhdw])$")
WEEK_SECONDS = 604800


@dataclass(frozen=True)
class Interval:
    amount: int
    unit: str
    seconds: int


def parse_interval(text: str) -> Interval:
    match = _INTERVAL_RE.match(text)
    if not match:
        raise ValueError(
            "Ungültiges Intervall; erwartet wird z.B. 30s, 5m, 1h, 1d oder 1w"
        )
    amount = int(match.group(1))
    unit = match.group(2)
    if unit == "w" and amount != 1:
        raise ValueError("Wochenintervalle werden nur als 1w unterstützt")
    return Interval(amount=amount, unit=unit, seconds=amount * _UNIT_SECONDS[unit])


def infer_interval(timestamps: Iterable[int]) -> int | None:
    unique = sorted(set(timestamps))
    if len(unique) < 2:
        return None
    diffs = [unique[i] - unique[i - 1] for i in range(1, len(unique))]
    counts = Counter(diffs)
    max_count = max(counts.values())
    return min(diff for diff, count in counts.items() if count == max_count)


def is_on_grid(epoch_seconds: int, interval_seconds: int, weekly: bool) -> bool:
    if weekly:
        if epoch_seconds % 86400 != 0:
            return False
        dt = datetime.fromtimestamp(epoch_seconds, timezone.utc)
        return dt.weekday() == 0
    return epoch_seconds % interval_seconds == 0


def format_interval(seconds: int | None) -> str:
    if seconds is None:
        return "unbekannt"
    if seconds % WEEK_SECONDS == 0 and seconds >= WEEK_SECONDS:
        return f"{seconds // WEEK_SECONDS}w"
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"
