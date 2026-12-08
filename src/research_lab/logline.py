"""ISO-UTC time at the start of every recorder log line (P1), so outages in the logs can be dated.

Only stdout log lines use this. Data files, status.json and the recorders' own clock are untouched:
the time comes from the caller's ``_log_now()`` (wall clock), never from the recorder ``clock``.
"""
from __future__ import annotations

from datetime import datetime, timezone


def stamp(moment: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS.mmmZ`` in UTC, milliseconds cut off (not rounded)."""
    utc = moment.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def emit(text: str, moment: datetime) -> None:
    """Print ``text``; every line of it (also an empty one inside) gets the same time prefix."""
    prefix = stamp(moment)
    for line in text.splitlines() or [""]:
        print(f"{prefix} {line}", flush=True)
