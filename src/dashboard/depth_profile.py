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
# about ±4 %, measured 07.12.). Uzi 07.12. 15:13 (screenshot BTC 1m): the perp book ended about 150 USDT from the price
# and showed a single wall, so 1m to 5m read the same deep spot book (shifted onto the perp price, one shared cache).
DEEP_TFS = frozenset({"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w", "1M"})
LONG_SHARE = 0.001     # 4h and above
MAX_ROWS = 400         # rows per side handed to the chart
WALLS = 3              # biggest rows per side named as walls
MAX_BYTES = 2_000_000
PROVENANCE = "BINANCE_PUBLIC_DEPTH_DISPLAY"
# "Important" orders (Uzi 07.12.2026: "wirklich kalibrierte Genauigkeit"). Measured on the live BTC spot book the same
# day: a fixed 5x of the median of all rows marked about 110 rows as big, because the book thins out away from the
# price. A row now counts against its neighbours: at least WALL_X times the median of the WALL_WINDOW rows on each
# side, and in the top WALL_PCT of the whole side. Touching big rows form one wall; the WALL_TOP biggest per side go to
# the chart with their standing time, measured on this server across all visitors.
WALL_WINDOW = 25
WALL_X = 4.0
WALL_PCT = 0.90
WALL_TOP = 6
CONFIRM_S = 60.0       # a wall seen for this long counts as standing; younger ones may be pulled again (spoofing)
KEEP_SHARE = 0.5       # a wall that shrinks below half its biggest size starts again
FORGET_S = 300.0       # no book read for this long: nobody watched, standing times start again
# Walls that vanish (Uzi 10.12.2026 "go wand", after a reel on spoofing: 1,200 contracts pulled one tick before the
# price came, nothing traded). A standing wall that is gone from the book is sorted by where the price is now:
# "eaten" = the price reached the wall's rows, "pulled" = the price came within NEAR_ROWS rows but not to it,
# "vanished" = the price was far away (says nothing). The book is read only every few seconds and only while someone
# watches, so a touch between two reads is missed: a hint, not proof.
NEAR_ROWS = 5
GONE_KEEP_S = 1800.0   # how long a vanished wall stays on the chart
GONE_MAX = 12          # at most this many per book view
PERP_TICKER = "https://fapi.binance.com/fapi/v1/ticker/bookTicker?"
STREAM_SYMBOL = "BTCUSDT"  # the one book the live stream keeps (depth_stream.py)

Fetch = Callable[[str, str, int], Mapping[str, Any]]


def plan(symbol: str, market: str, timeframe: str | None) -> tuple[str, int, float, float]:
    """(book market, levels, row share, cache seconds) for a view: the perp book holds at most 1000 levels,
    so every view reads the deeper spot book (5000 levels, about ±4 % on BTC)."""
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


def fetch_mid(symbol: str) -> float | None:
    """Mid of the USD-M perpetual (bookTicker, weight 2): the chart draws perp candles, the deep book is spot, so the
    rows are moved by the difference (measured 07.12.2026 on BTC: perp 18 to 29 USDT under spot, two rows of 10)."""
    with urlopen(PERP_TICKER + urlencode({"symbol": symbol}), timeout=5) as response:
        data = json.loads(response.read(10_000))
    bid, ask = float(data["bidPrice"]), float(data["askPrice"])
    return (bid + ask) / 2 if bid > 0 and ask > 0 else None


def find_walls(rows: Sequence[Sequence[float]], step: float, side: str) -> list[dict[str, Any]]:
    """Rows (nearest the price first) -> the ``WALL_TOP`` biggest walls of one side, biggest first.

    A row is big when it holds at least ``WALL_X`` times the median of its neighbours and lies in the top
    ``WALL_PCT`` of its side; big rows at most one empty row apart form one wall (``low``..``high``, ``peak`` = its
    biggest row, ``x`` = how many times the neighbours the peak holds)."""
    if not rows or not step:
        return []
    sizes = [float(q) for _, q in rows]
    cut = sorted(sizes)[min(len(sizes) - 1, int(len(sizes) * WALL_PCT))]
    big = []
    for i, (price, qty) in enumerate(rows):
        near = sorted(sizes[max(0, i - WALL_WINDOW): i + WALL_WINDOW + 1])
        local = near[len(near) // 2]
        if qty >= cut and qty >= WALL_X * local:
            big.append((float(price), float(qty), qty / local if local else 0.0))
    walls: list[dict[str, Any]] = []
    for price, qty, x in sorted(big):
        last = walls[-1] if walls else None
        if last and price - last["high"] <= 2 * step + 1e-9:
            last["high"] = price
            last["qty"] += qty
            if qty > last["peak_qty"]:
                last.update(peak=price, peak_qty=qty, x=x)
        else:
            walls.append({"side": side, "low": price, "high": price, "peak": price, "peak_qty": qty, "qty": qty, "x": x})
    walls.sort(key=lambda w: -w["qty"])
    out = []
    for w in walls[:WALL_TOP]:
        out.append({"side": side, "low": w["low"], "high": w["high"], "peak": w["peak"], "qty": round(w["qty"], 6),
                    "usd": round(w["qty"] * w["peak"], 2), "x": round(w["x"], 1)})
    return out


class WallClock:
    """Since when each wall stands, per book view, measured on the server from book read to book read.

    A wall keeps its start time while a wall of the same side overlapping its rows (one row of slack) holds at least
    ``KEEP_SHARE`` of its biggest size; otherwise, or after ``FORGET_S`` without a read, the clock starts again. A wall
    already there at the first read gets ``from_start``: it stood at least that long, maybe much longer.

    With ``mid`` and ``rows`` (the book's rows per side, ``{"ask": [[price, qty], ...], "bid": [...]}``) a standing
    wall that is no longer in the book is kept in ``gone`` for ``GONE_KEEP_S``, sorted by ``classify``."""

    def __init__(self) -> None:
        self.views: dict[Any, dict[str, Any]] = {}

    def update(self, key: Any, walls: list[dict[str, Any]], read_at: float, step: float,
               mid: float | None = None, rows: Mapping[str, Sequence[Sequence[float]]] | None = None,
               traded: Callable[[float, float, float], float] | None = None) -> list[dict[str, Any]]:
        view = self.views.get(key)
        if view is None or read_at - view["last"] > FORGET_S or read_at < view["last"]:
            view = {"since": read_at, "last": read_at, "walls": [], "gone": []}
        elif read_at == view["last"] and view.get("out") is not None:
            return view["out"]  # the same book again: same answer
        known, matched = [], set()
        for wall in walls:
            match = next((old for old in view["walls"] if old["side"] == wall["side"]
                          and old["low"] - step <= wall["high"] + 1e-9 and wall["low"] - step <= old["high"] + 1e-9
                          and wall["qty"] >= KEEP_SHARE * old["max_qty"]), None)
            if match:
                matched.add(id(match))
            first = match["first"] if match else read_at
            max_qty = max(wall["qty"], match["max_qty"]) if match else wall["qty"]
            known.append({**wall, "first": first, "max_qty": max_qty})
        if mid is not None and rows is not None:
            for old in view["walls"]:
                if id(old) in matched or view["last"] - old["first"] < CONFIRM_S:
                    continue  # still there, or too young to count (a young wall is only outlined anyway)
                kind = classify(old, mid, step, rows.get(old["side"]) or [])
                got = None
                if kind and traded:  # trades are counted only for a wall that is really gone (a scan costs time)
                    got = traded(old["low"] - step, old["high"] + step, old["first"])
                    kind = classify(old, mid, step, rows.get(old["side"]) or [], got)
                if kind:
                    view["gone"].append({"side": old["side"], "low": old["low"], "high": old["high"],
                                         "peak": old["peak"], "qty": round(old["max_qty"], 6),
                                         "usd": round(old["max_qty"] * old["peak"], 2), "kind": kind,
                                         "stood_s": round(view["last"] - old["first"]), "at": read_at,
                                         "traded": None if got is None else round(got, 6), "proof": got is not None})
        view["gone"] = [g for g in view["gone"] if read_at - g["at"] <= GONE_KEEP_S][-GONE_MAX:]
        view.update(last=read_at, walls=known)
        out = []
        for wall in known:
            stand = read_at - wall["first"]
            out.append({k: v for k, v in wall.items() if k not in ("first", "max_qty")}
                       | {"standing_s": round(stand), "from_start": wall["first"] == view["since"],
                          "confirmed": stand >= CONFIRM_S})
        view["out"] = out
        self.views[key] = view
        return out

    def gone(self, key: Any) -> list[dict[str, Any]]:
        """Vanished walls of a view, newest last, with ``ago_s`` counted to the view's last book read."""
        view = self.views.get(key)
        if not view:
            return []
        return [{k: v for k, v in g.items() if k != "at"} | {"ago_s": round(view["last"] - g["at"])}
                for g in view["gone"]]


def classify(wall: Mapping[str, Any], mid: float, step: float, rows: Sequence[Sequence[float]],
             traded: float | None = None) -> str | None:
    """A standing wall missing from the top list -> "eaten", "pulled", "vanished", or None when it is not gone.

    With ``traded`` (the quantity traded at its rows while it stood, from the live stream) "eaten" needs at least
    ``KEEP_SHARE`` of its biggest size traded; less is "pulled" near the price, even when the price reached it.

    None when its rows (one row of slack) still hold at least ``KEEP_SHARE`` of its biggest size (it only dropped out
    of the ``WALL_TOP`` list) or when it lies beyond the rows read (nothing known there)."""
    low, high = wall["low"] - step - 1e-9, wall["high"] + step + 1e-9
    if sum(float(q) for p, q in rows if low <= float(p) <= high) >= KEEP_SHARE * wall["max_qty"]:
        return None
    ask = wall["side"] == "ask"
    if rows:
        edge = max(float(p) for p, _ in rows) if ask else min(float(p) for p, _ in rows)
        if (ask and wall["low"] > edge) or (not ask and wall["high"] < edge):
            return None
    dist = wall["low"] - mid if ask else mid - wall["high"]
    if traded is not None:
        if traded >= KEEP_SHARE * wall["max_qty"]:
            return "eaten"
        return "pulled" if dist <= NEAR_ROWS * step + 1e-9 else "vanished"
    if dist <= 0:
        return "eaten"
    return "pulled" if dist <= NEAR_ROWS * step + 1e-9 else "vanished"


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


def profile(book: Mapping[str, Any], symbol: str, market: str, now: datetime | None = None, share: float = ROW_SHARE,
            ref_mid: float | None = None) -> dict[str, Any]:
    """Book -> rows for the chart. Bids are floored to their row, asks ceiled, so no row holds both sides.

    ``bids``/``asks``: ``[row price, quantity]`` nearest the price first; ``walls``: the ``WALLS`` biggest rows per
    side; ``max_qty``: the biggest row of both sides (the chart scales the bars to it); ``important``: the walls of
    ``find_walls``; ``low``/``high``: where the book read ends (nothing is known beyond); ``shift``: ``ref_mid`` minus
    the book mid, added by the chart to every price when a spot book is drawn on perp candles.
    """
    now = now or datetime.now(timezone.utc)
    bids, asks = _levels(book.get("bids") or []), _levels(book.get("asks") or [])
    out: dict[str, Any] = {"symbol": symbol, "market": "perp" if market == "perp" or symbol in PERP_ONLY else "spot",
                           "as_of": now.isoformat(), "provenance": PROVENANCE, "step": None, "mid": None,
                           "bids": [], "asks": [], "walls": [], "max_qty": None, "median_qty": None, "note": None,
                           "important": [], "gone": [], "low": None, "high": None, "shift": 0.0}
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
    out["important"] = find_walls(out["asks"], step, "ask") + find_walls(out["bids"], step, "bid")
    out["low"], out["high"] = out["bids"][-1][0], out["asks"][-1][0]  # the outermost rows sent
    if ref_mid and math.isfinite(ref_mid) and ref_mid > 0 and abs(ref_mid / mid - 1) < 0.01:
        out["shift"] = round(ref_mid - mid, 8)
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

    def __init__(self, fetch: Fetch | None = None, ticker: Callable[[str], float | None] | None = None) -> None:
        self.fetch = fetch or fetch_depth
        self.ticker = ticker if ticker is not None or fetch is not None else fetch_mid  # tests inject neither network
        self.clock = WallClock()
        self.stream: Any = None  # depth_stream.DepthStream when TIM_DEPTH_STREAM=1 (BTC spot, every second)
        self.stream_ref: tuple[float, float | None] = (-1e18, None)  # (when, perp mid) for the stream book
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

    def _ref_mid(self, symbol: str, market: str) -> float | None:
        """Perp mid read right after a spot book (weight 2, booked on the perp budget); None when it fails."""
        if market != "spot" or self.ticker is None:
            return None
        with self.lock:
            now = time.monotonic()
            if self._budget_left("perp", now) < 2:
                return None
            self.spent["perp"].append((now, 2))
        try:
            return self.ticker(symbol)
        except Exception:  # noqa: BLE001 - without it the rows are drawn at spot prices and the chart says so
            return None

    def _traded(self, symbol: str, market: str, limit: int) -> Callable[[float, float, float], float] | None:
        """Traded quantity at a wall's rows from the live stream (BTC spot deep book only), else None."""
        if self.stream is None or market != "spot" or limit != DEEP_LIMIT or symbol != STREAM_SYMBOL:
            return None
        return self.stream.trades.qty

    def _stream_ref(self, symbol: str) -> float | None:
        """Perp mid for a stream book, read at most every ``TTL`` seconds (weight 2)."""
        at, ref = self.stream_ref
        if time.monotonic() - at >= TTL:
            ref = self._ref_mid(symbol, "spot")
            self.stream_ref = (time.monotonic(), ref)
        return ref

    def stream_view(self, symbol: str, share: float, entry: tuple) -> None:
        """Track the walls of one row height with a stream book (depth_stream.tick, once a second)."""
        key = (symbol, "spot", DEEP_LIMIT)
        out = profile(entry[1], symbol, "spot", now=entry[2], share=share)
        if out["step"]:
            with self.lock:
                self.clock.update((key, share), out["important"], entry[0], out["step"], mid=out["mid"],
                                  rows={"ask": out["asks"], "bid": out["bids"]}, traded=self.stream.trades.qty)

    def get(self, symbol: str | None, market: str | None, timeframe: str | None = None) -> dict[str, Any]:
        symbol = symbol if symbol in SYMBOLS else "BTCUSDT"
        chart = "perp" if market == "perp" or symbol in PERP_ONLY else "spot"
        market, limit, share, ttl = plan(symbol, market or "spot", timeframe)
        key = (symbol, market, limit)

        def view(entry: tuple) -> dict[str, Any]:
            ref = entry[3] if len(entry) > 3 and chart == "perp" and market == "spot" else None
            out = profile(entry[1], symbol, market, now=entry[2], share=share, ref_mid=ref)  # as_of = when the book was read
            if out["step"]:
                with self.lock:
                    out["important"] = self.clock.update((key, share), out["important"], entry[0], out["step"],
                                                         mid=out["mid"], rows={"ask": out["asks"], "bid": out["bids"]},
                                                         traded=self._traded(symbol, market, limit))
                    out["gone"] = self.clock.gone((key, share))
            out["chart_market"] = chart
            if live:
                out["live"] = True
            return out

        live = False
        if self.stream is not None and market == "spot" and limit == DEEP_LIMIT and symbol == STREAM_SYMBOL:
            got = self.stream.book()
            if got is not None:
                live = True
                return view((*got, self._stream_ref(symbol) if chart == "perp" else None))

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
                    raw = self.fetch(symbol, market, limit)
                    entry = (time.monotonic(), raw, datetime.now(timezone.utc), self._ref_mid(symbol, market))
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
