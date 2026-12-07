"""Read-only OpenMarket fetch for CALLPLAN-1: one coin, six requests, closed intervals only.

Requests (BINANCE_FUTURES, ``<COIN>USDT``): 4h candles over 6 days, 1h candles over 120 h (enough to settle a plan), TRADE_AGG buy/sell, open interest,
funding and volume profile over 72 h. Every missing piece is written to ``notes`` and the plan goes on without it;
nothing is filled in.

Depth: the current key answers 403 for any window that starts more than about 6 days back (probed 07.12.2026:
4h x 36 ok, 4h x 42 / 1h x 168 / 1d x 30 forbidden), so plans have to be settled within that time (hold max 72 h). OpenMarket allows about 10 weighted requests per window, so a small pause sits between
requests and a coin list is worked through one coin at a time.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from src.market_data.providers.openmarket.client import OpenMarketClient
from src.market_data.providers.openmarket.context_schemas import (
    FUNDING_RATE,
    OPEN_INTEREST,
    VOLUME_PROFILE,
    closed_points,
    parse_context_series,
    summarize_profile,
)
from src.market_data.providers.openmarket.errors import OpenMarketError
from src.market_data.providers.openmarket.schemas import INTERVAL_SECONDS, parse_candles

EXCHANGE = "BINANCE_FUTURES"
CANDLES = "TRADE_SIDE_AGNOSTIC_AGG"
PER_SIDE = "TRADE_AGG"
PAUSE_S = 1.2


class UnknownSymbol(Exception):
    """OpenMarket does not know this symbol on the exchange (INVALID_SYMBOL)."""


def raw_symbol(coin: str) -> str:
    coin = coin.upper().strip().lstrip("$")
    return coin if coin.endswith("USDT") else f"{coin}USDT"


def _window(interval: str, span_s: int, now: int) -> tuple[int, int]:
    step = INTERVAL_SECONDS[interval]
    end = now // step * step
    return end - span_s, span_s


def _candles(client: OpenMarketClient, symbol: str, interval: str, span_s: int, now: int, *, per_side: bool = False) -> list[Any]:
    start, period = _window(interval, span_s, now)
    data_type = PER_SIDE if per_side else CANDLES
    expected = {"type": data_type, "exchange": EXCHANGE, "rawSymbol": symbol, "interval": interval}
    response = client.get_points({"type": data_type, "exchange": EXCHANGE, "rawSymbol": symbol, "interval": interval,
                                  "from": start, "period": period})
    parsed = parse_candles(response.payload, per_side=per_side, expected=expected)
    points, _, _ = closed_points(parsed.points, from_seconds=start, period_seconds=period,
                                 interval_seconds=INTERVAL_SECONDS[interval], now_seconds=now)
    return sorted(points, key=lambda p: (p.timestamp_ns, p.side or ""))


def _context(client: OpenMarketClient, symbol: str, data_type: str, span_s: int, now: int) -> list[Any]:
    start, period = _window("HOUR", span_s, now)
    expected = {"type": data_type, "exchange": EXCHANGE, "rawSymbol": symbol, "interval": "HOUR"}
    response = client.get_points({"type": data_type, "exchange": EXCHANGE, "rawSymbol": symbol, "interval": "HOUR",
                                  "from": start, "period": period})
    parsed = parse_context_series(response.payload, data_type=data_type, expected=expected)
    points, _, _ = closed_points(parsed.points, from_seconds=start, period_seconds=period,
                                 interval_seconds=3600, now_seconds=now)
    return sorted(points, key=lambda p: p.timestamp_ns)


def _row(p: Any) -> dict[str, float]:
    return {"t": p.timestamp_ns // 1_000_000_000, "o": float(p.open), "h": float(p.high), "l": float(p.low),
            "c": float(p.close), "v": float(p.volume)}


def market(coin: str, *, client: OpenMarketClient | None = None, now: int | None = None,
           sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Market dict for ``engine`` (see its docstring). Raises ``UnknownSymbol`` for coins OpenMarket does not list."""
    client = client or OpenMarketClient()
    now = int(time.time()) if now is None else now
    symbol = raw_symbol(coin)
    notes = ["quelle=OpenMarket BINANCE_FUTURES, nur geschlossene Intervalle",
             "Orderflow=TRADE_AGG BUY/SELL (Aggressor-Seite auf REST nicht dokumentiert, nur ein Punkt von fünf)"]
    out: dict[str, Any] = {"symbol": symbol, "now": now, "c4h": [], "c1h": [], "flow1h": [], "oi1h": [],
                           "profile": None, "funding": None, "notes": notes}
    try:
        out["c4h"] = [_row(p) for p in _candles(client, symbol, "FOUR_HOURS", 36 * 4 * 3600, now)]
    except OpenMarketError as exc:
        if getattr(exc, "provider_code", None) == "INVALID_SYMBOL":
            raise UnknownSymbol(symbol) from None
        raise
    def c1h() -> None:
        out["c1h"] = [_row(p) for p in _candles(client, symbol, "HOUR", 120 * 3600, now)]

    def flow() -> None:
        by_t: dict[int, dict[str, float]] = {}
        for p in _candles(client, symbol, "HOUR", 72 * 3600, now, per_side=True):
            by_t.setdefault(p.timestamp_ns // 1_000_000_000, {})[p.side] = float(p.volume)
        out["flow1h"] = [{"t": t, "buy": s["BUY"], "sell": s["SELL"]} for t, s in sorted(by_t.items())
                         if "BUY" in s and "SELL" in s]

    def oi() -> None:
        out["oi1h"] = [{"t": p.timestamp_ns // 1_000_000_000 + 3600, "c": float(p.close)}
                       for p in _context(client, symbol, OPEN_INTEREST, 72 * 3600, now)]

    def funding() -> None:
        points = _context(client, symbol, FUNDING_RATE, 72 * 3600, now)
        out["funding"] = float(points[-1].close) if points else None

    def profile() -> None:
        summary = summarize_profile(_context(client, symbol, VOLUME_PROFILE, 72 * 3600, now))
        if summary is not None:
            out["profile"] = {"poc": float(summary.point_of_control), "vah": float(summary.value_area_high),
                              "val": float(summary.value_area_low)}

    steps = [("1h-Kerzen", c1h), ("Orderflow", flow), ("offene Positionen", oi), ("Funding", funding),
             ("Volumenprofil", profile)]
    for name, step in steps:
        sleep(PAUSE_S)
        try:
            step()
        except OpenMarketError as exc:
            notes.append(f"fehlt: {name} ({exc.kind.value})")
    return out
