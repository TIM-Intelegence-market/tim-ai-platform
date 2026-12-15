"""Estimated liquidation heatmap for the Control Center, from Binance's public futures data.

The runtime (main.py) calls ``refresh`` every few minutes for each chart coin. It reads two
public Binance futures endpoints (no key, no account): the open interest history and the
candles of the same period, computes the estimate with ``src.liquidation_map`` and stores it
in ``DashboardState.liquidation``. Consumers:

- ``/api/liquidation`` (full estimate plus age and freshness),
- the interactive chart: model key ``liquidation`` (heat cells, layer "liq") and two levels
  (strongest cluster above and below the price).

An estimate for display and analysis context only: nothing here trades, writes a plan or
changes a score. A failed read keeps the last estimate, which then turns stale.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from src.liquidation_map.heatmap import DISPLAY_LEVERAGE_MIX, DISPLAY_MAINTENANCE_MARGIN, Candle, build_heatmap

BINANCE_FUTURES = "https://fapi.binance.com"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
# 4h grid for the chart (Uzi 08.11.2026: "TIM soll definitiv im 4h raster arbeiten"). Binance keeps
# 30 days of open interest history, so 500 asked periods give about 180 (30 days).
# The S12 study keeps its own frozen 30m grid (src/research_lab/liquidations/snapshots.py).
PERIOD = "4h"
PERIOD_SECONDS = 4 * 3600
LIMIT = 500
REFRESH_SECONDS = 300
STALE_AFTER = timedelta(minutes=20)
TIMEOUT_SECONDS = 15
MAX_BYTES = 4_000_000
LEVEL_COLOR = {"above": "#ff6b3d", "below": "#3fb6ff"}
# Short-term map like CoinGlass "Model 1" (Uzi 15.12.2026: "die beste Heatmap kopieren"): 5m open interest of the
# last 3 days, for chart timeframes up to 1h. Stored next to the 4h map under "<symbol>:5m". Measured 15.12. on 25 days
# of real Binance liquidations (1 to 3 days of memory compared): 3 days hit best and steadiest.
SHORT_PERIOD = "5m"
SHORT_PERIOD_SECONDS = 300
SHORT_PERIODS = 3 * 24 * 12  # 864 periods = 3 days; Binance gives at most 500 open interest rows per call
SHORT_MAX_CELLS = 1200
SHORT_MAX_TF_SECONDS = 3600

log = logging.getLogger(__name__)
Fetch = Callable[[str, Mapping[str, str]], Any]


def _fetch_json(path: str, params: Mapping[str, str]) -> Any:
    url = f"{BINANCE_FUTURES}{path}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": "TIM-ControlCenter/1 (read-only)"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("binance response too large")
    return json.loads(body)


def parse_open_interest(rows: Any) -> dict[int, float]:
    """``/futures/data/openInterestHist`` rows -> {epoch seconds: open interest in coins}."""
    if not isinstance(rows, list):
        raise ValueError("open interest: answer is not a list")
    result = {}
    for row in rows:
        try:
            result[int(row["timestamp"]) // 1000] = float(row["sumOpenInterest"])
        except (KeyError, TypeError, ValueError):
            continue
    return result


def parse_candles(rows: Any) -> list[Candle]:
    """``/fapi/v1/klines`` rows -> candles (open time in epoch seconds)."""
    if not isinstance(rows, list):
        raise ValueError("klines: answer is not a list")
    result = []
    for row in rows:
        try:
            result.append(Candle(time=int(row[0]) // 1000, high=float(row[2]), low=float(row[3]), close=float(row[4])))
        except (IndexError, TypeError, ValueError):
            continue
    return result


def short_key(symbol: str) -> str:
    return f"{symbol}:{SHORT_PERIOD}"


def fetch_short_heatmap(symbol: str = "BTCUSDT", fetch: Fetch | None = None, now: datetime | None = None) -> dict[str, Any]:
    """The 5m map of the last 3 days: open interest in pages of 500 (newest first), candles in one call."""
    fetch = fetch or _fetch_json
    oi: dict[int, float] = {}
    end: int | None = None
    while len(oi) < SHORT_PERIODS + 1:
        params = {"symbol": symbol, "period": SHORT_PERIOD, "limit": str(LIMIT), **({"endTime": str(end)} if end else {})}
        page = parse_open_interest(fetch("/futures/data/openInterestHist", params))
        if not page or (end is not None and min(page) * 1000 >= end):
            break
        oi.update(page)
        end = min(page) * 1000 - 1
    if len(oi) < 2:
        raise ValueError("open interest: fewer than two snapshots")
    candles = parse_candles(fetch("/fapi/v1/klines", {"symbol": symbol, "interval": SHORT_PERIOD, "limit": str(SHORT_PERIODS)}))
    heat = build_heatmap(candles, oi, now or datetime.now(timezone.utc), symbol=symbol, period_seconds=SHORT_PERIOD_SECONDS,
                         leverage_mix=DISPLAY_LEVERAGE_MIX, maintenance_margin=DISPLAY_MAINTENANCE_MARGIN,
                         max_cells=SHORT_MAX_CELLS)
    return {**heat, "model": "short"}


def fetch_heatmap(symbol: str = "BTCUSDT", fetch: Fetch | None = None, now: datetime | None = None) -> dict[str, Any]:
    fetch = fetch or _fetch_json
    oi = parse_open_interest(fetch("/futures/data/openInterestHist", {"symbol": symbol, "period": PERIOD, "limit": str(LIMIT)}))
    candles = parse_candles(fetch("/fapi/v1/klines", {"symbol": symbol, "interval": PERIOD, "limit": str(LIMIT)}))
    if len(oi) < 2:
        raise ValueError("open interest: fewer than two snapshots")
    # Calibrated mix (07.12.2026, src/liquidation_map/calibration.py); S12 keeps the frozen defaults.
    return build_heatmap(candles, oi, now or datetime.now(timezone.utc), symbol=symbol, period_seconds=PERIOD_SECONDS,
                         leverage_mix=DISPLAY_LEVERAGE_MIX, maintenance_margin=DISPLAY_MAINTENANCE_MARGIN)


def refresh(state: Any, symbol: str, fetch: Fetch | None = None, now: datetime | None = None) -> dict[str, Any] | None:
    """Store a new estimate for ``symbol`` in ``state.liquidation``; None for symbols without futures data."""
    if symbol not in SYMBOLS:
        return None
    heatmap = fetch_heatmap(symbol, fetch=fetch, now=now)
    with state.lock:
        state.liquidation = {**state.liquidation, symbol: heatmap}
    try:
        short = fetch_short_heatmap(symbol, fetch=fetch, now=now)
    except (OSError, ValueError) as error:  # the 4h map stays; the short one turns stale and the chart falls back
        log.warning("short liquidation map failed for %s: %s: %s", symbol, type(error).__name__, error)
    else:
        with state.lock:
            state.liquidation = {**state.liquidation, short_key(symbol): short}
    return heatmap


def for_timeframe(liquidation: Mapping[str, Any] | None, symbol: str, seconds: int | None,
                  now: datetime | None = None) -> Mapping[str, Any] | None:
    """The 5m map for chart timeframes up to 1h while it is fresh, otherwise the 4h map."""
    if not liquidation:
        return None
    short = liquidation.get(short_key(symbol))
    if short and seconds is not None and seconds <= SHORT_MAX_TF_SECONDS:
        current = with_age(short, now)
        if current and not current["stale"]:
            return short
    return liquidation.get(symbol)


def with_age(heatmap: Mapping[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    if not heatmap:
        return None
    now = now or datetime.now(timezone.utc)
    age = now - datetime.fromisoformat(str(heatmap["as_of"]))
    return {**heatmap, "age_seconds": int(age.total_seconds()), "stale": age > STALE_AFTER}


# Measured 07.12.2026 with src/liquidation_map/calibration.py on Uzi's Mac: 89 windows of 24 h (every 6 h) against
# 69 672 real Binance BTC liquidations of the S12 record. Bright rows (at least 20 % of the strongest) caught 1.94 times
# what luck would (first half 2.21, second half 1.32); the old mix 1.26 (1.34 / 1.10). Weak, so shown as an estimate.
CALIBRATION = {"date": "2026-12-07", "windows": 89, "lift": 1.94, "lift_recent": 1.32, "lift_before": 1.26,
               "text": "Liquidations-Heatmap = Schätzung · geeicht 07.12.: helle Bänder trafen echte Liquidationen 1,3- bis 2-mal so oft wie Zufall",
               "text_en": "Liquidation heatmap = estimate · calibrated 07.12.: bright bands hit real liquidations 1.3 to 2 times as often as chance"}


# Measured 15.12.2026 on Uzi's Mac (vergleich_5m_4h.py in project files liq-heatmap-2026-12-15): 99 windows of 6 h
# (every 6 h, 20.11.-14.12.) against 84 353 real Binance BTC liquidations. 5m map with 3 days of memory: bright rows got
# 1.53 times their share (halves 1.46 / 1.58) and caught 16 % of the liquidation dollars; the 4h map 1.83 (2.10 / 1.23)
# but only 1.5 %, because its bright rows lie mostly far from the price.
CALIBRATION_SHORT = {"date": "2026-12-15", "windows": 99, "lift": 1.53, "lift_recent": 1.58, "lift_before": 1.46,
                     "text": "Kurzfrist-Karte (5 Min, 3 Tage) = Schätzung · geprüft 15.12.: helle Bänder trafen echte Liquidationen 1,5-mal so oft wie Zufall",
                     "text_en": "Short-term map (5 min, 3 days) = estimate · checked 15.12.: bright bands hit real liquidations 1.5 times as often as chance"}


def chart_layer(heatmap: Mapping[str, Any] | None, first_time: int, now: datetime | None = None) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    """Heat cells for the chart (model key ``liquidation``), cluster levels (group "liq") and notes.

    Cells that ended before the first candle on screen are dropped; a stale estimate draws nothing.
    """
    current = with_age(heatmap, now)
    if current is None:
        return None, [], []
    if current["stale"]:
        return None, [], [f"Liquidations-Heatmap: Binance-Stand ist {current['age_seconds'] // 60} min alt, ausgeblendet."]
    cells = [dict(c) for c in current["cells"] if c["end"] is None or c["end"] > first_time]
    short = current.get("model") == "short"
    layer = {"step": current["step"], "max_usd": current["max_usd"], "as_of": current["as_of"], "cells": cells,
             "source": current["source"], "calibration": CALIBRATION_SHORT if short else CALIBRATION,
             "model": "short" if short else "4h"}
    drawings = []
    as_of = datetime.fromisoformat(str(current["as_of"]))
    start = (as_of - timedelta(days=1)).isoformat()
    for where, name, note in (("above", "Liq-Cluster oben (Modell)", "stärkste geschätzte Short-Liquidationen über dem Preis"),
                              ("below", "Liq-Cluster unten (Modell)", "stärkste geschätzte Long-Liquidationen unter dem Preis")):
        cluster = current["analysis"].get(f"cluster_{where}")
        if not cluster:
            continue
        drawings.append({"group": "liq", "tf": "Liq", "name": name, "label": name,
                         "price": float(cluster["price"]), "start": start, "note": note,
                         "color": LEVEL_COLOR[where], "style": "dashed"})
    if short:
        return layer, drawings, ["Liquidations-Heatmap (Kurzfrist, 5 Min, 3 Tage): Modell aus Open Interest und Preis, "
                                 "keine echten Liquidationen; geprüft am 15.12.: helle Bänder trafen 1,5-mal so oft wie Zufall (schwach)."]
    return layer, drawings, ["Liquidations-Heatmap: Modell aus Open Interest und Preis, keine echten Liquidationen; geeicht am 07.12. "
                             "an 5 Wochen echter Binance-Liquidationen: helle Bänder trafen 1,3- bis 2-mal so oft wie Zufall (schwach)."]
