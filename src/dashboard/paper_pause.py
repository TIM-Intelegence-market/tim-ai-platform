"""Pause for all paper journals and shadows of the runtime (22.12.2026).

While the file exists, the runtime writes no paper trade and no shadow entry; chart, recording, history and the
analysis of ``keep_analysis`` go on.
The file is read in every round, so switching needs no restart. The journal files stay as they are.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

PAUSE_FILE = Path("data/journal/PAPIER_AUS")


def paused(path: Path | None = None) -> bool:
    return (path or PAUSE_FILE).exists()


def since(path: Path | None = None) -> float | None:
    """Start of the running pause (when the file was made) as epoch seconds; None while paper trading is on."""
    try:
        return (path or PAUSE_FILE).stat().st_mtime
    except OSError:
        return None


def keep_analysis(state: Any) -> None:
    """The analysis that otherwise runs beside the journals: explained price moves and the market picture, no trade."""
    from src.dashboard import lagebild, level_overview, move_context

    log = logging.getLogger(__name__)
    series = state.chart_series()
    try:
        move_context.update(move_context.DEFAULT_PATH, series, move_context.sources_from_state(state))
    except Exception:  # noqa: BLE001 - an explanation must not stop the runtime
        log.warning("move context update failed", exc_info=True)
    try:
        with state.lock:
            live = dict(state.orderflow_live or {})
            footprint = state.footprint
        view = level_overview.build(series, None, footprint or None, live or None)
        if view:
            lagebild.nur_bild(lagebild.DEFAULT_PATH, view, level_overview._trend(series, view))
    except Exception:  # noqa: BLE001 - the market picture must not stop the runtime
        log.warning("market picture update failed", exc_info=True)
