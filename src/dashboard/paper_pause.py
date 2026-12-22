"""Pause for all paper journals and shadows of the runtime (22.12.2026).

While the file exists, the runtime writes no paper trade and no shadow entry; chart, recording and history go on.
The file is read in every round, so switching needs no restart. The journal files stay as they are.
"""
from __future__ import annotations

from pathlib import Path

PAUSE_FILE = Path("data/journal/PAPIER_AUS")


def paused(path: Path | None = None) -> bool:
    return (path or PAUSE_FILE).exists()
