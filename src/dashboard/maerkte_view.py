"""US stocks and gold next to Bitcoin, in one line for the market read (Uzi 28.12.2026).

Words the newest row of ``research_lab.kontext.maerkte``. Context only: it has no vote in the lean of the market read.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from src.dashboard import basis_view

OLD_AFTER_S = 3 * 3600  # one row an hour; an older one is left out
NAMES = {"nasdaq": ("QQQUSDT", "Nasdaq", "Nasdaq"), "sp500": ("SPYUSDT", "S&P 500", "S&P 500"), "gold": ("XAUUSDT", "Gold", "gold")}


def load(directory: Path | None = None, now: float | None = None) -> dict[str, Any] | None:
    """The newest row, or None when there is none, it is unreadable or too old."""
    now = time.time() if now is None else now
    try:
        path = sorted((directory or basis_view.folder().parent / "maerkte" / "zusammenhang").glob("????-??-??.jsonl"))[-1]
        row = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        return row if 0 <= now - datetime.fromisoformat(row["stunde"]).timestamp() <= OLD_AFTER_S else None
    except (OSError, IndexError, KeyError, TypeError, ValueError):
        return None


def _word(r: float, de: bool) -> str:
    if r <= -0.15:
        return "gegenläufig zu" if de else "against"
    if r < 0.15:
        return "unabhängig von" if de else "independently of"
    if r < 0.35:
        return "leicht mit" if de else "slightly with"
    if r < 0.6:
        return "deutlich mit" if de else "clearly with"
    return "sehr eng mit" if de else "very closely with"


def text(lang: str = "en", row: Mapping[str, Any] | None = None, now: float | None = None, coin: str = "BTCUSDT") -> str:
    """24h change of the three markets, then how BTC moved with them over 30 days; empty without a fresh row."""
    row = load(now=now) if row is None else row
    if not row:
        return ""
    de = lang == "de"

    def number(value: float, form: str) -> str:
        out = f"{value:{form}}"
        return (out.replace(".", ",") if de else out).replace("-", "−")

    try:
        moves = [f"{names[1 if de else 2] if de or key != 'gold' else 'Gold'} {number(row['kurse'][names[0]]['aenderung_24h'], '+.1f')}{' %' if de else '%'}"
                 for key, names in NAMES.items() if row["kurse"][names[0]]["aenderung_24h"] is not None]
        links = [f"{_word(r, de)} {names[1 if de else 2]} ({number(r, '.2f')})"
                 for key, names in NAMES.items() if (r := row["zusammenhang"][coin][key]["30t"]) is not None]
    except (KeyError, TypeError, ValueError):
        return ""
    parts = []
    if moves:
        parts.append(", ".join(moves) + (" in 24 h." if de else " in 24h."))
    if links:
        parts.append(f"Bitcoin lief in den letzten 30 Tagen {', '.join(links)}; 1 wäre völliger Gleichlauf, 0 gar keiner. Beschreibung, kein Signal." if de else
                      f"Over the last 30 days Bitcoin moved {', '.join(links)}; 1 is full lockstep, 0 none. A description, not a signal.")
    return " ".join(parts)
