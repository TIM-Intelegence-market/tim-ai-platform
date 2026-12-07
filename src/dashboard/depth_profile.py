"""Live order book depth beside the price scale (Uzi 06.12.2026, after an orderflow reel: "genau so ein Chart").

The reel shows the resting limit orders as a histogram at the right edge of the chart: red bars above the price
(sell orders), green bars below (buy orders), the bar length is the size waiting at that price. TIM reads the
public Binance order book (REST ``depth``, 1000 levels per side, no key), puts it into price rows and hands it to the
chart (group "depth", ``/api/chart/depth``). The browser asks every few seconds while the layer is on.

Display only, no signal: a resting order can be pulled at any moment (spoofing), and 1000 levels cover only a
narrow band around the price (on BTC perp roughly ±0.3 % to ±1 %).
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode
from urllib.request import urlopen

SPOT_DEPTH = "https://api.binance.com/api/v3/depth?"
PERP_DEPTH = "https://fapi.binance.com/fapi/v1/depth?"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XMRUSDT", "PAXGUSDT")
PERP_ONLY = frozenset({"XMRUSDT"})
LIMIT = 1000           # levels per side (spot weight 50, perp weight 20 per request)
DEEP_LIMIT = 5000      # deep book for 1h and above (Uzi 06.12.2026: "auf 4H das Orderbuch rechts"); spot only, weight 250
TTL = 5.0              # seconds a perp book is reused (weight 20): at most 240 weight a minute per symbol
SPOT_TTL = 10.0        # near spot book (weight 50): at most 300 a minute per symbol
DEEP_TTL = 30.0        # deep spot book for 15m and up (weight 250): twice a minute per symbol, 500 weight
FAIL_PAUSE = 30.0      # no request for this long after a failure
# Request weight per minute and market for all depth calls of this process (Binance allows 6000 spot and 2400 perp
# per IP; the trade recorders use the rest). Codex P30: one visitor with BTC 4h + ETH 5m needs 250 + 300 = 550.
WEIGHT_BUDGET = {"spot": 2400, "perp": 1200}
ROW_SHARE = 0.0001     # row height about 0.01 % of price, rounded up to 1, 2 or 5 x 10^n (BTC near 90k: 10 USDT)
# Coarser rows on longer views, so the bars stay readable: view timeframe -> share of price per row.
TF_SHARE = {"1m": 0.0001, "3m": 0.0001, "5m": 0.0001, "15m": 0.0002, "30m": 0.0002, "1h": 0.0005, "2h": 0.0005}
# Uzi 07.12.2026 ("viel zu wenig", the perp book covered only about ±0.3 %): from 15m up the deep spot book (on BTC
# about ±4 %, measured 07.12.); 1m to 5m keep the fast near book.
DEEP_TFS = frozenset({"15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w", "1M"})
LONG_SHARE = 0.001     # 4h and above
MAX_ROWS = 400         # rows per side handed to the chart
WALLS = 3              # biggest rows per side named as walls
MAX_BYTES = 2_000_000
PROVENANCE = "BINANCE_PUBLIC_DEPTH_DISPLAY"

Fetch = Callable[[str, str, int], Mapping[str, Any]]


def plan(symbol: str, market: str, timeframe: str | None) -> tuple[str, int, float, float]:
    """(book market, levels, row share, cache seconds) for a view: the perp book holds at most 1000 levels,
    so views from 15m up read the deeper spot book (5000 levels, about ±4 % on BTC)."""
    share = TF_SHARE.get(timeframe or "", LONG_SHARE if timeframe in DEEP_TFS else ROW_SHARE)
    if timeframe in DEEP_TFS and symbol not in PERP_ONLY:
        return "spot", DEEP_LIMIT, share, DEEP_TTL
    book = "perp" if market == "perp" or symbol in PERP_ONLY else "spot"
    return book, LIMIT, share, (TTL if book == "perp" else SPOT_TTL)


def row_step(price: float, share: float = ROW_SHARE) -> float:
    """Row height: ``share`` of the price rounded up to a nice number (1, 2 or 5 times a power of ten)."""
    if not math.isfinite(price) or price <= 0:
        return 1.0
    raw = price * share
    power = 10 ** math.floor(math.log10(raw))
    for nice in (1, 2, 5, 10):
        if nice * power >= raw - 1e-12:
            return float(nice * power)
    return float(10 * power)


def fetch_depth(symbol: str, market: str, limit: int = LIMIT) -> Mapping[str, Any]:
    """Public Binance order book (spot or USD-M perpetual). Network errors go to the caller."""
    if symbol not in SYMBOLS:
        raise ValueError("Unsupported symbol")
    perp = market == "perp" or symbol in PERP_ONLY
    query = urlencode({"symbol": symbol, "limit": min(int(limit), LIMIT if perp else DEEP_LIMIT)})
    with urlopen((PERP_DEPTH if perp else SPOT_DEPTH) + query, timeout=8) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("answer too large")
    book = json.loads(raw)
    if not isinstance(book, dict) or not isinstance(book.get("bids"), list) or not isinstance(book.get("asks"), list):
        raise TypeError("Invalid depth response")
    return book


def _levels(rows: Sequence[Sequence[Any]]) -> list[tuple[float, float]]:
    out = []
    for row in rows:
        try:
            price, qty = float(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(price) and math.isfinite(qty) and price > 0 and qty > 0:
            out.append((price, qty))
    return out


def profile(book: Mapping[str, Any], symbol: str, market: str, now: datetime | None = None, share: float = ROW_SHARE) -> dict[str, Any]:
    """Book -> rows for the chart. Bids are floored to their row, asks ceiled, so no row holds both sides.

    ``bids``/``asks``: ``[row price, quantity]`` nearest the price first; ``walls``: the ``WALLS`` biggest rows per
    side; ``max_qty``: the biggest row of both sides (the chart scales the bars to it).
    """
    now = now or datetime.now(timezone.utc)
    bids, asks = _levels(book.get("bids") or []), _levels(book.get("asks") or [])
    out: dict[str, Any] = {"symbol": symbol, "market": "perp" if market == "perp" or symbol in PERP_ONLY else "spot",
                           "as_of": now.isoformat(), "provenance": PROVENANCE, "step": None, "mid": None,
                           "bids": [], "asks": [], "walls": [], "max_qty": None, "median_qty": None, "note": None}
    if not bids or not asks:
        out["note"] = "Orderbuch leer oder nicht lesbar."
        return out
    best_bid, best_ask = max(p for p, _ in bids), min(p for p, _ in asks)
    if best_bid >= best_ask:  # crossed or locked book: a broken answer, nothing is drawn
        out["note"] = "Orderbuch ungültig (bestes Kaufgebot nicht unter bestem Verkaufsangebot)."
        return out
    mid = (best_bid + best_ask) / 2
    step = row_step(mid, share)
    rows: dict[str, dict[float, float]] = {"bids": {}, "asks": {}}
    for price, qty in bids:
        key = round(math.floor(price / step + 1e-9) * step, 8)
        rows["bids"][key] = rows["bids"].get(key, 0.0) + qty
    for price, qty in asks:
        key = round(math.ceil(price / step - 1e-9) * step, 8)
        rows["asks"][key] = rows["asks"].get(key, 0.0) + qty
    out["bids"] = [[p, round(q, 6)] for p, q in sorted(rows["bids"].items(), reverse=True)[:MAX_ROWS]]
    out["asks"] = [[p, round(q, 6)] for p, q in sorted(rows["asks"].items())[:MAX_ROWS]]
    out["step"], out["mid"] = step, round(mid, 8)
    sizes = sorted(q for _, q in out["bids"] + out["asks"])
    out["max_qty"] = sizes[-1]
    out["median_qty"] = sizes[len(sizes) // 2]  # the chart's filter calls a row "big" against this
    for side, name in (("bids", "bid"), ("asks", "ask")):
        for price, qty in sorted(out[side], key=lambda r: -r[1])[:WALLS]:
            out["walls"].append({"side": name, "price": price, "qty": qty, "usd": round(price * qty, 2)})
    return out


def weight(market: str, limit: int) -> int:
    """Binance request weight of one depth call (spot: 50 up to 1000 levels, 250 above; perp: 20 at 1000)."""
    if market == "perp":
        return 20
    return 250 if limit > 1000 else 50


class DepthCache:
    """One raw book per (symbol, market, levels) for ``TTL`` seconds, shared by every view that reads it (the row
    height is applied afterwards); all requests together stay under ``WEIGHT_BUDGET`` per minute, and after a failure
    the exchange gets ``FAIL_PAUSE`` seconds (Codex P30: 1h and 4h fetched the same deep book twice). Only visitors of
    the same book wait for each other; the network call runs outside the shared lock."""

    def __init__(self, fetch: Fetch | None = None) -> None:
        self.fetch = fetch or fetch_depth
        self.lock = threading.Lock()
        self.key_locks: dict[tuple[str, str, int], threading.Lock] = {}  # single flight per book
        self.books: dict[tuple[str, str, int], tuple[float, Mapping[str, Any], datetime]] = {}
        self.spent: dict[str, deque[tuple[float, int]]] = {"spot": deque(), "perp": deque()}  # (time, weight), last minute
        self.failed_at: float | None = None

    def _budget_left(self, market: str, now: float) -> int:
        spent = self.spent[market]
        while spent and now - spent[0][0] >= 60.0:
            spent.popleft()
        return WEIGHT_BUDGET[market] - sum(w for _, w in spent)

    def get(self, symbol: str | None, market: str | None, timeframe: str | None = None) -> dict[str, Any]:
        symbol = symbol if symbol in SYMBOLS else "BTCUSDT"
        market, limit, share, ttl = plan(symbol, market or "spot", timeframe)
        key = (symbol, market, limit)

        def view(entry: tuple[float, Mapping[str, Any], datetime]) -> dict[str, Any]:
            return profile(entry[1], symbol, market, now=entry[2], share=share)  # as_of = when the book was read

        with self.lock:
            cached = self.books.get(key)
        if cached and time.monotonic() - cached[0] < ttl:
            return view(cached)
        error = None
        with self.lock:
            key_lock = self.key_locks.setdefault(key, threading.Lock())
        with key_lock:
            # Another visitor may have fetched this book while this one waited: use it.
            cost = weight(market, limit)
            with self.lock:
                cached = self.books.get(key)
                now = time.monotonic()
                if cached and now - cached[0] < ttl:
                    fresh = cached
                else:
                    fresh = None
                    if self.failed_at is not None and now - self.failed_at < FAIL_PAUSE:
                        error = "Börse nicht erreichbar, neuer Versuch in Kürze."
                    elif self._budget_left(market, now) < cost:
                        error = "Abrufgrenze erreicht, neuer Versuch in Kürze."
                    else:
                        self.spent[market].append((now, cost))  # booked before the call, failures count too
            if fresh:
                return view(fresh)
            if error is None:
                started = time.monotonic()
                try:
                    entry = (time.monotonic(), self.fetch(symbol, market, limit), datetime.now(timezone.utc))
                    shown = view(entry)
                except Exception as exc:  # noqa: BLE001 - network trouble must not break the page
                    with self.lock:
                        self.failed_at = time.monotonic()
                    error = f"Orderbuch nicht erreichbar ({type(exc).__name__})."
                else:
                    with self.lock:
                        # A failure of another book while this call ran keeps its pause (Codex P30).
                        if self.failed_at is not None and self.failed_at < started:
                            self.failed_at = None
                        self.books[key] = entry
                    return shown
        if cached:
            return {**view(cached), "note": f"{error} Zeige Stand von vor {int(time.monotonic() - cached[0])} s."}
        return {"symbol": symbol, "market": market, "as_of": None, "provenance": PROVENANCE, "step": None, "mid": None,
                "bids": [], "asks": [], "walls": [], "max_qty": None, "median_qty": None, "note": error}


CACHE = DepthCache()
