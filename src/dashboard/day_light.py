"""Tages-Ampel (Uzi 24.12.2026, "ampel"): is today a calm or a restless BTC day, and how far do such days usually go?

Display only: no direction, no trade, nothing reads it. Forecast and split are those of study S59
(docs/research_lab/studien/S59_BERICHT.md): the frozen GARCH-4h of S15 (vol_4h.PARAMS), as of 08:00 UTC, carried
forward 24 hours, above or below the median forecast of the study days. Split and moves are fixed; where they
come from and what they do not say: docs/research_lab/studien/S59_TAGES_AMPEL.md.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from src.research_lab import vol_4h
from src.research_lab.studies.s15 import Garch
from src.research_lab.studies.s59 import day_ahead_vol

SYMBOL = "BTCUSDT"
START_HOUR = 8  # UTC, as in S59
SPLIT = 67.93  # median forecast of the 718 study days (31.12.2020 to 30.12.2022), percent per year
# |price 09:00 UTC to 08:00 UTC next day| in percent on those days: mean, and the size one day in five exceeded
MOVES = {"restless": {"mean": 3.1, "one_in_five": 5.0}, "calm": {"mean": 2.2, "one_in_five": 3.4}}


def day_light(candles_4h: Sequence[Mapping[str, Any]], now: datetime) -> dict[str, Any] | None:
    """The light from the last 08:00 UTC to the next, or None when the candle closing at that hour is missing."""
    start = now.astimezone(timezone.utc).replace(hour=START_HOUR, minute=0, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    used = vol_4h.closed_4h(candles_4h, start)
    if not used or start.timestamp() - vol_4h._seconds(used[-1]["close_time"]) > 1:  # Binance closes at :59.999
        return None
    variance = vol_4h.forecast_variance(vol_4h.returns_4h(used, start), SYMBOL)
    if variance is None:
        return None
    vol = day_ahead_vol(Garch(*vol_4h.PARAMS[SYMBOL]), variance)
    state = "restless" if vol > SPLIT else "calm"
    move = MOVES[state]
    return {"state": state, "from": start.isoformat(), "until": (start + timedelta(days=1)).isoformat(),
            "move_pct": move["mean"], "move_usd": round(float(used[-1]["close"]) * move["mean"] / 100, -2),
            "one_in_five_pct": move["one_in_five"], "forecast": round(vol, 1), "split": SPLIT}
