"""Live Binance spot order book and trades for the chart's order book layer (Uzi 10.12.2026 "go strom bau").

Before, the chart read the deep spot book by REST at most every 30 s and only while someone watched, so a wall
pulled within seconds was missed (depth_profile.WallClock). This keeps one local BTCUSDT spot book from the public
diff stream ``btcusdt@depth@100ms`` (snapshot + diffs, Binance "How to manage a local order book correctly", spot
rules: drop ``u`` <= L, the first event needs ``U`` <= L+1 <= ``u``, every later one ``U`` == previous ``u`` + 1) and
the trades of ``btcusdt@aggTrade``. Every second the walls of all row heights are tracked, whether a chart is open
or not, and a vanished wall is sorted with the trades at its rows: traded at least half its size = eaten, else
pulled (near the price) or vanished (far away).

Off unless ``TIM_DEPTH_STREAM=1`` (Uzi: the service starts only on his word). No key, nothing is traded. When the
stream is not valid or older than ``FRESH_S``, the chart falls back to the REST book as before.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.request import urlopen

from src.research_lab.depth.book import ASK, BID, SCALE
from src.research_lab.depth.sync import DepthSync

SYMBOL = "BTCUSDT"
STREAM_URL = "wss://stream.binance.com:9443/stream?streams=btcusdt@depth@100ms/btcusdt@aggTrade"
SNAPSHOT_URL = "https://api.binance.com/api/v3/depth?symbol=BTCUSDT&limit=5000"  # weight 250, only after (re)connect or gap
SNAPSHOT_MIN_S = 30.0
FRESH_S = 3.0           # a book older than this is not used
TRADES_KEEP_S = 2400.0  # trades kept for sorting vanished walls (longer than depth_profile.GONE_KEEP_S)
LEVELS = 5000           # levels per side handed on, like the REST deep book
ROTATE_S = 23 * 3600.0  # Binance closes a connection after 24 h
TICK_S = 1.0


class SpotDepthSync(DepthSync):
    """DepthSync with the spot sequence rules (spot events carry no ``pu``)."""

    def on_event(self, ev: dict) -> str:
        if self.valid:
            if int(ev["U"]) != (self.last_u or 0) + 1:
                self.counts.gaps += 1
                self.invalidate()
                self._buffer.append(ev)
                return "gap"
            self._apply(ev)
            return "applied"
        return super().on_event(ev)

    def _bridge(self, ev: dict) -> str:
        last_id = self._snapshot_id
        assert last_id is not None
        if int(ev["u"]) <= last_id:
            self.counts.dropped += 1
            return "dropped"
        if int(ev["U"]) > last_id + 1:
            self.counts.stale_snapshots += 1
            self._snapshot_id = None
            self._buffer.append(ev)
            return "stale"
        self._snapshot_id = None
        self.valid = True
        self._apply(ev)
        return "applied"


def fetch_snapshot() -> dict:
    with urlopen(SNAPSHOT_URL, timeout=10) as response:
        return json.loads(response.read(5_000_000))


class Trades:
    """Trades of the last ``TRADES_KEEP_S``: (monotonic time, price, qty, exchange trade time in ms)."""

    def __init__(self) -> None:
        self.rows: deque[tuple[float, float, float, int]] = deque()
        self.lock = threading.Lock()
        self.cover_ms: int | None = None  # trade time from which no trade is missing (None after a lost connection)

    def add(self, at: float, price: float, qty: float, t_ms: int = 0) -> None:
        with self.lock:
            self.rows.append((at, price, qty, t_ms))
            if self.cover_ms is None and t_ms:
                self.cover_ms = t_ms
            while self.rows and at - self.rows[0][0] > TRADES_KEEP_S:
                self.rows.popleft()
                if self.rows and self.cover_ms is not None:
                    self.cover_ms = max(self.cover_ms, self.rows[0][3])

    def lost(self) -> None:
        """Trades are missing from here until the stream is back: whole candles only from the next trade on."""
        with self.lock:
            self.cover_ms = None

    def qty(self, low: float, high: float, since: float) -> float:
        with self.lock:
            return sum(q for t, p, q, _ in self.rows if t >= since and low <= p <= high)

    def since(self, start_ms: int) -> tuple[int | None, float | None, list[tuple[int, float, float]]]:
        """(cover_ms, monotonic time of the newest trade, [(trade ms, price, qty)] from ``start_ms`` on)."""
        with self.lock:
            last = self.rows[-1][0] if self.rows else None
            return self.cover_ms, last, [(t_ms, p, q) for _, p, q, t_ms in self.rows if t_ms >= start_ms]


class DepthStream:
    """The stream state; ``feed``/``on_snapshot`` are plain methods so tests run without a network."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.sync = SpotDepthSync()
        self.trades = Trades()
        self.lock = threading.Lock()
        self.last_event: float | None = None
        self.read_wall: datetime | None = None
        self.last_snapshot = -1e18
        self.counts = {"depth": 0, "trades": 0, "gaps": 0, "snapshots": 0, "snapshot_errors": 0, "reconnects": 0}

    def feed(self, data: Mapping[str, Any]) -> None:
        kind = data.get("e")
        if data.get("s") != SYMBOL:
            return
        now = self.clock()
        if kind == "depthUpdate":
            with self.lock:
                if self.sync.on_event(dict(data)) == "gap":
                    self.counts["gaps"] += 1
                self.counts["depth"] += 1
                self.last_event = now
                self.read_wall = datetime.now(timezone.utc)
        elif kind == "aggTrade":
            try:
                self.trades.add(now, float(data["p"]), float(data["q"]), int(data.get("T") or 0))
            except (KeyError, TypeError, ValueError):
                return
            self.counts["trades"] += 1

    def on_snapshot(self, snap: Mapping[str, Any]) -> None:
        with self.lock:
            self.sync.on_snapshot(dict(snap))
            self.counts["snapshots"] += 1

    def lost(self) -> None:
        with self.lock:
            self.sync.invalidate()
            self.counts["reconnects"] += 1
        self.trades.lost()

    def book(self) -> tuple[float, dict[str, Any], datetime] | None:
        """(monotonic read time, book like the REST answer, wall-clock time) or None when not valid or stale."""
        with self.lock:
            if not self.sync.valid or self.last_event is None or self.clock() - self.last_event > FRESH_S:
                return None
            bids = [[p / SCALE, q / SCALE] for p, q in self.sync.book.top(BID, LEVELS)]
            asks = [[p / SCALE, q / SCALE] for p, q in self.sync.book.top(ASK, LEVELS)]
            return self.last_event, {"bids": bids, "asks": asks}, self.read_wall or datetime.now(timezone.utc)

    # --- network -------------------------------------------------------------------------------------------------
    async def run(self, fetch: Callable[[], dict] = fetch_snapshot) -> None:
        import websockets  # requirements.txt; imported here so the dashboard starts without it when the stream is off

        while True:
            started = time.monotonic()
            try:
                async with websockets.connect(STREAM_URL, open_timeout=15, ping_interval=20, max_size=2**22) as ws:
                    while time.monotonic() - started < ROTATE_S:
                        raw = await asyncio.wait_for(ws.recv(), timeout=60)
                        msg = json.loads(raw)
                        self.feed(msg.get("data", msg) if isinstance(msg, dict) else {})
                        if self.sync.needs_snapshot and time.monotonic() - self.last_snapshot >= SNAPSHOT_MIN_S:
                            self.last_snapshot = time.monotonic()
                            try:
                                self.on_snapshot(await asyncio.to_thread(fetch))
                            except Exception:  # noqa: BLE001 - retried after SNAPSHOT_MIN_S
                                self.counts["snapshot_errors"] += 1
            except Exception:  # noqa: BLE001 - any network trouble: mark the book invalid and reconnect
                pass
            self.lost()
            await asyncio.sleep(5)


def tick(stream: DepthStream, cache: Any) -> None:
    """Track the walls of every row height once with the newest stream book (charts open or not)."""
    from src.dashboard import depth_profile as dp

    entry = stream.book()
    if entry is None:
        return
    for share in sorted(set(dp.TF_SHARE.values()) | {dp.LONG_SHARE}):
        cache.stream_view(SYMBOL, share, entry)


def _opening(t_ms: int, anchor_ms: int, step: int) -> tuple[int, int]:
    """Open and close of the candle holding ``t_ms``, on the exchange's own grid: ``anchor_ms`` is the open of one of
    its candles (weeks start on Monday, epoch multiples on Thursday), months follow the calendar."""
    if step <= 28 * 86_400_000:
        opened = anchor_ms + (t_ms - anchor_ms) // step * step
        return opened, opened + step
    start = datetime.fromtimestamp(t_ms / 1000, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def live_candles(rows: list[dict[str, Any]], interval_s: int, stream: DepthStream | None = None,
                 now: datetime | None = None) -> list[dict[str, Any]]:
    """Spot BTCUSDT klines with the newest candles from the stream's trades (Uzi 10.12.2026 "kurs live"); a new
    list when the trades were used, else ``rows`` itself.

    The klines are cached up to 10 s (chart_live.KlineCache), so the last candle lagged up to 15 s and a new minute
    showed late. Candles that opened after ``cover_ms`` (no trade missing) are rebuilt from the trades, new candles
    up to now are added, and an older open candle only gets its high, low and close moved (its volume stays the
    exchange's). Without a fresh stream (no trade for ``FRESH_S``) the klines come back unchanged.
    """
    stream = stream if stream is not None else STREAM
    if stream is None or not rows or interval_s <= 0:
        return rows
    now = now or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    step = interval_s * 1000
    last_open = int(datetime.fromisoformat(str(rows[-1]["open_time"])).timestamp() * 1000)
    cover, last_at, trades = stream.trades.since(last_open - step)
    if cover is None or last_at is None or stream.clock() - last_at > FRESH_S or not trades:
        return rows
    out = [dict(r) for r in rows]
    by_open = {int(datetime.fromisoformat(str(r["open_time"])).timestamp() * 1000): r for r in out}
    buckets: dict[int, list[tuple[float, float]]] = {}
    closes: dict[int, int] = {}
    for t_ms, price, qty in trades:
        opened, closes_at = _opening(t_ms, last_open, step)
        closes[opened] = closes_at
        buckets.setdefault(opened, []).append((price, qty))
    template = out[-1]
    for opened in sorted(buckets):
        ticks = buckets[opened]
        prices = [p for p, _ in ticks]
        row = by_open.get(opened)
        if row is None:
            if opened < last_open:
                continue  # older than the klines shown: nothing to add
            row = dict(template, open_time=datetime.fromtimestamp(opened / 1000, timezone.utc).isoformat(),
                       close_time=datetime.fromtimestamp(closes[opened] / 1000, timezone.utc).isoformat(),
                       open=prices[0], volume=0.0, provenance=LIVE_PROVENANCE)
            row["high"], row["low"] = prices[0], prices[0]
            out.append(row)
            by_open[opened] = row
        if opened >= cover:  # every trade of this candle is known: the candle from the trades alone
            row.update(open=prices[0], high=max(prices), low=min(prices), volume=sum(q for _, q in ticks))
        else:
            row.update(high=max(row["high"], *prices), low=min(row["low"], *prices))
        row["close"] = prices[-1]
        row["closed"] = closes[opened] <= now_ms
    out.sort(key=lambda r: str(r["open_time"]))
    return out


LIVE_PROVENANCE = "BINANCE_PUBLIC_AGGTRADE_STREAM"
STREAM: DepthStream | None = None


def start(cache: Any) -> DepthStream | None:
    """Start the stream and the once-a-second wall tracking in daemon threads when ``TIM_DEPTH_STREAM=1``."""
    global STREAM
    if os.environ.get("TIM_DEPTH_STREAM") != "1" or STREAM is not None:
        return STREAM
    STREAM = DepthStream()
    cache.stream = STREAM
    threading.Thread(target=lambda: asyncio.run(STREAM.run()), name="tim-depth-stream", daemon=True).start()

    def loop() -> None:
        while True:
            time.sleep(TICK_S)
            try:
                tick(STREAM, cache)
            except Exception:  # noqa: BLE001 - the chart falls back to REST; the next second tries again
                pass

    threading.Thread(target=loop, name="tim-depth-walls", daemon=True).start()
    return STREAM
