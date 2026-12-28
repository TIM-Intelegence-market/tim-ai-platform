"""Monkey Bands: which side of the order book is heavier, as coloured zones around the price (Uzi 28.12.2026).

Uzi uses "MonkeyBands V3 (Orderbook Imbalance Overlay)" on mmt.gg and wants it in TIM. This is TIM's own version after
the rule the indicator explains in its settings window; no code was taken. Four distance bands around the price; in each
one the waiting buy orders below are held against the waiting sell orders above at the same distance:

    ratio = (bids - asks) / (bids + asks), in USD, added up over six spot exchanges

A ratio beyond the band's thresholds lights the band up in three strengths: green under the price (more buy orders), red
above it (more sell orders). When the ratio changes sign, the band stays dark for two candles (flip lock). Distances and
thresholds are the ones set in Uzi's own MMT workspace, read on 28.12.2026.

The exchanges publish the present book only, so the history starts with the first reading and grows from there. Measured
on 28.12.2026 (BTC): Coinbase, Kraken and Bitfinex answer with the book out to 10 % and more, Binance and OKX end near
2.5 % and Bybit near 1 %. A venue counts in a band only as far as it shows BOTH sides, so a book that ends earlier on one
side never looks like an imbalance. The two outer bands therefore rest on three exchanges.

Display only, no signal: a waiting order can be pulled at any moment. Public endpoints, no key.
"""
from __future__ import annotations

import gzip
import json
import math
import time
from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

SYMBOL = "BTCUSDT"
# (inner %, outer %, thresholds for more bids, thresholds for more asks)
BANDS = (
    (1.0, 2.5, (0.30, 0.45, 0.63), (0.25, 0.45, 0.60)),
    (2.5, 4.5, (0.30, 0.45, 0.60), (0.20, 0.35, 0.50)),
    (4.5, 7.0, (0.20, 0.35, 0.55), (0.20, 0.30, 0.40)),
    (7.0, 10.0, (0.15, 0.30, 0.50), (0.15, 0.25, 0.45)),
)
FLIP_LOCK = 2            # candles a band stays dark after its ratio changed sign
EVERY_S = 120            # one reading every two minutes ...
LEAD_S = 10              # ... ten seconds before the full one, so a closing candle ends on a fresh reading
READING_MAX_AGE_S = 240  # the open candle, and candles shorter than this, may use a reading this old
CARRY_S = 600            # a venue that fails keeps its last reading this long, so one failed call does not colour a band
MIN_VENUES = 4           # fewer venues than this: no reading at all
MIN_BAND_VENUES = 2      # a band never rests on one venue alone
DAYS_KEPT = 400          # in memory; the files keep everything
MAX_BYTES = 20_000_000
TIMEOUT_S = 20
DATA_DIR = Path("data/monkey_bands")

Levels = list[tuple[float, float]]
Books = tuple[Levels, Levels]  # bids, asks as (price, quantity)
Fetch = Callable[[str], Any]


def _pairs(rows: Sequence[Sequence[Any]]) -> Levels:
    return [(float(r[0]), float(r[1])) for r in rows]


def _kraken(data: Any) -> Books:
    result = data["result"]
    return tuple([(float(r["price"]), float(r["qty"])) for r in result[side]] for side in ("bids", "asks"))  # type: ignore[return-value]


def _bitfinex(data: Any) -> Books:  # [price, count, amount], a negative amount is an ask
    return [(float(r[0]), float(r[2])) for r in data if r[2] > 0], [(float(r[0]), -float(r[2])) for r in data if r[2] < 0]


# Kraken in 10 USD rows (100 ticks) and Bitfinex in 100 USD rows (P2) reach far beyond 10 %; finer rows end at 3 to 6 %.
VENUES: dict[str, tuple[str, Callable[[Any], Books]]] = {
    "binance": ("https://api.binance.com/api/v3/depth?symbol=BTCUSDT&limit=5000", lambda d: (_pairs(d["bids"]), _pairs(d["asks"]))),
    "coinbase": ("https://api.exchange.coinbase.com/products/BTC-USD/book?level=2", lambda d: (_pairs(d["bids"]), _pairs(d["asks"]))),
    "kraken": ("https://api.kraken.com/0/public/GroupedBook?pair=XBTUSD&depth=1000&grouping=100", _kraken),
    "bitfinex": ("https://api-pub.bitfinex.com/v2/book/tBTCUSD/P2?len=250", _bitfinex),
    "bybit": ("https://api.bybit.com/v5/market/orderbook?category=spot&symbol=BTCUSDT&limit=1000",
              lambda d: (_pairs(d["result"]["b"]), _pairs(d["result"]["a"]))),
    "okx": ("https://www.okx.com/api/v5/market/books-full?instId=BTC-USDT&sz=5000",
            lambda d: (_pairs(d["data"][0]["bids"]), _pairs(d["data"][0]["asks"]))),
}


def fetch_json(url: str) -> Any:
    request = Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "python-client"})
    deadline = time.monotonic() + TIMEOUT_S  # for the whole answer: the socket timeout alone lets a trickle run on
    with urlopen(request, timeout=TIMEOUT_S) as response:
        raw = b""
        while chunk := response.read1(1 << 18):
            raw += chunk
            if len(raw) > MAX_BYTES or time.monotonic() > deadline:
                raise ValueError("answer too large or too slow")
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    if len(raw) > MAX_BYTES:
        raise ValueError("answer too large")
    return json.loads(raw)


def band_sums(bids: Levels, asks: Levels) -> dict[str, Any]:
    """One venue's book -> ``mid``, ``reach`` (% shown on both sides) and per band ``[bid USD, ask USD]`` or None."""
    bids = [(p, q) for p, q in bids if math.isfinite(p) and math.isfinite(q) and p > 0 and q > 0]
    asks = [(p, q) for p, q in asks if math.isfinite(p) and math.isfinite(q) and p > 0 and q > 0]
    if not bids or not asks:
        raise ValueError("empty side")
    best_bid, best_ask = max(p for p, _ in bids), min(p for p, _ in asks)
    if best_bid >= best_ask:
        raise ValueError("crossed book")
    mid = (best_bid + best_ask) / 2
    # one formula and one rounding for both sides: a level at the same distance is in or out on both
    below = [(round((mid - p) / mid * 100, 9), p * q) for p, q in bids]
    above = [(round((p - mid) / mid * 100, 9), p * q) for p, q in asks]
    reach = min(max(d for d, _ in below), max(d for d, _ in above))
    sums: list[list[float] | None] = []
    for inner, outer, _, _ in BANDS:
        end = min(outer, reach)
        if end <= inner:
            sums.append(None)
            continue
        sums.append([sum(usd for d, usd in side if inner < d <= end) for side in (below, above)])
    return {"mid": mid, "reach": round(reach, 2), "bands": sums}


def strength(ratio: float | None, band: int) -> int:
    """-3 to 3: how many thresholds the ratio passes, positive = more bids; 0 = balanced or unknown."""
    if ratio is None:
        return 0
    _, _, bull, bear = BANDS[band]
    return sum(ratio >= t for t in bull) if ratio > 0 else -sum(-ratio >= t for t in bear)


class MonkeyBands:
    """The record: one line per reading in ``<directory>/BTCUSDT-YYYY-MM.jsonl``. Not thread-safe: one runner calls it."""

    def __init__(self, directory: Path | str = DATA_DIR, fetch: Fetch | None = None, clock: Callable[[], float] | None = None) -> None:
        self.directory = Path(directory)
        self.fetch = fetch or fetch_json
        self.clock = clock or time.time
        self.rows: list[tuple[int, tuple[float | None, ...]]] = []  # (time s, ratio per band)
        self.last: dict[str, tuple[float, dict[str, Any]]] = {}     # venue -> (time, band_sums)
        self.venues: list[int] = [0] * len(BANDS)                   # venues behind each band of the newest reading
        self.errors: dict[str, str] = {}

    def load(self) -> None:
        oldest = datetime.fromtimestamp(self.clock(), UTC) - timedelta(days=DAYS_KEPT)
        rows: dict[int, dict[str, Any]] = {}
        for path in sorted(self.directory.glob(f"{SYMBOL}-*.jsonl")):
            if path.stem[-7:] < oldest.strftime("%Y-%m"):
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    if len(row["bands"]) == len(BANDS):
                        rows[int(row["t"])] = row
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut off by a crash
        self.rows = [(t, self._ratios(row["bands"])) for t, row in sorted(rows.items()) if t >= oldest.timestamp()]
        if rows:
            self.venues = [b[2] if b else 0 for b in rows[max(rows)]["bands"]]

    @staticmethod
    def _ratios(bands: Sequence[Sequence[float] | None]) -> tuple[float | None, ...]:
        return tuple((b[0] - b[1]) / (b[0] + b[1]) if b and b[0] + b[1] > 0 else None for b in bands)

    def _venue(self, name: str) -> dict[str, Any]:
        url, parse = VENUES[name]
        return band_sums(*parse(self.fetch(url)))

    def read(self) -> bool:
        """Ask every venue once, add them up and append the reading. False when too few venues answered."""
        self.errors = {}
        with ThreadPoolExecutor(3) as pool:
            jobs = {name: pool.submit(self._venue, name) for name in VENUES}
        now = self.clock()  # after the last answer: a reading never lands in a candle that closed before it was known
        for name, job in jobs.items():
            try:
                self.last[name] = (now, job.result())
            except Exception as error:  # noqa: BLE001 - one exchange down must not stop the others
                self.errors[name] = f"{type(error).__name__}: {error}"[:200]
        used = {name: found for name, (at, found) in self.last.items() if now - at <= CARRY_S}
        if len(used) < MIN_VENUES or len(self.errors) == len(VENUES):
            return False
        bands: list[list[float] | None] = []
        for i in range(len(BANDS)):
            parts = [found["bands"][i] for found in used.values() if found["bands"][i]]
            bands.append([round(sum(p[0] for p in parts)), round(sum(p[1] for p in parts)), len(parts)] if len(parts) >= MIN_BAND_VENUES else None)
        row = {"t": int(now), "mid": round(sorted(f["mid"] for f in used.values())[len(used) // 2], 2), "bands": bands,
               "reach": {name: found["reach"] for name, found in used.items()}}
        if self.errors:
            row["failed"] = sorted(self.errors)
        self.directory.mkdir(parents=True, exist_ok=True)
        month = datetime.fromtimestamp(now, UTC).strftime("%Y-%m")
        with (self.directory / f"{SYMBOL}-{month}.jsonl").open("ab+") as file:
            if file.tell():
                file.seek(-1, 2)
                if file.read(1) != b"\n":  # a line cut off by a crash must not swallow this one
                    file.write(b"\n")
            file.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
        self.rows.append((int(now), self._ratios(bands)))
        self.venues = [b[2] if b else 0 for b in bands]
        while self.rows[0][0] < now - DAYS_KEPT * 86_400:
            self.rows.pop(0)
        return True

    def store(self) -> dict[str, Any]:
        """What the chart needs (``DashboardState.monkey_bands``)."""
        return {"symbol": SYMBOL, "rows": list(self.rows), "venues": list(self.venues)}


def chart_bands(store: Mapping[str, Any] | None, candles: Sequence[Mapping[str, Any]], interval_s: int, symbol: str,
                now: datetime) -> dict[str, Any] | None:
    """The layer for the shown candles; None without a record for this symbol.

    A closed candle takes the last reading before its close, the open candle the newest one if it is fresh.
    ``points``: ``[candle time, close, strength of band 1..4]`` with -3 to 3, only candles with a lit band. ``now``:
    ratio, strength and ``flipped`` (dark after a change of sign) per band of the newest candle, None without a reading."""
    if not store or store.get("symbol") != symbol or not store.get("rows") or not candles:
        return None
    rows = store["rows"]
    times = [t for t, _ in rows]
    points: list[list[float]] = []
    side = [0] * len(BANDS)
    dark = [0] * len(BANDS)
    current = None
    last_close = int(candles[-1]["time"]) + interval_s
    if interval_s > 7 * 86_400:  # a month ends with the calendar, not after 31 days
        last_close = int((datetime.fromtimestamp(int(candles[-1]["time"]), UTC) + timedelta(days=32)).replace(day=1).timestamp())
    for i, candle in enumerate(candles):
        opened = int(candle["time"])
        closes = int(candles[i + 1]["time"]) if i + 1 < len(candles) else last_close
        end = min(closes, int(now.timestamp()) + 1)
        oldest = end - READING_MAX_AGE_S if end < closes else min(opened, end - READING_MAX_AGE_S)
        k = bisect_left(times, end) - 1
        if k < 0 or times[k] < oldest:
            side, dark, current = [0] * len(BANDS), [0] * len(BANDS), None
            continue
        ratios = rows[k][1]
        lit, flipped = [], []
        for b, ratio in enumerate(ratios):
            sign = 0 if not ratio else (1 if ratio > 0 else -1)
            if sign and side[b] and sign != side[b]:
                dark[b] = FLIP_LOCK
            side[b] = sign or side[b]
            lit.append(0 if dark[b] else strength(ratio, b))
            flipped.append(dark[b] > 0)
            dark[b] = max(0, dark[b] - 1)
        if any(lit):
            points.append([opened, float(candle["close"]), *lit])
        current = [{"ratio": None if r is None else round(r, 2), "strength": s, "flipped": f} for r, s, f in zip(ratios, lit, flipped, strict=True)]
    if times[-1] < now.timestamp() - READING_MAX_AGE_S or int(now.timestamp()) >= last_close + READING_MAX_AGE_S:
        current = None  # no reading for a while, or the candles themselves are old: nothing counts as the present
    return {"bands": [[inner, outer] for inner, outer, _, _ in BANDS], "points": points, "now": current,
            "venues": list(store.get("venues") or []), "since": datetime.fromtimestamp(times[0], UTC).isoformat(),
            "updated_at": datetime.fromtimestamp(times[-1], UTC).isoformat()}


async def run(state: Any, stop: Any, directory: Path | str = DATA_DIR, log: Any = None, bands: MonkeyBands | None = None) -> None:
    """Runtime loop (main.py): a reading every ``EVERY_S``; every failure is logged, nothing stops."""
    import asyncio

    bands = bands or MonkeyBands(directory)
    try:
        await asyncio.to_thread(bands.load)
        with state.lock:
            state.monkey_bands = bands.store()
    except Exception as error:  # noqa: BLE001 - an unreadable file must not stop the runtime
        if log:
            log.warning("monkey bands: saved readings unreadable: %s: %s", type(error).__name__, error)
    while not stop.is_set():
        try:
            read = await asyncio.to_thread(bands.read)
            if bands.errors and log:
                log.warning("monkey bands: %s%s", bands.errors, "" if read else " - no reading")
            if read:
                with state.lock:
                    state.monkey_bands = bands.store()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - chart data must not stop the runtime
            if log:
                log.warning("monkey bands: %s: %s", type(error).__name__, error)
        wait = EVERY_S - (bands.clock() + LEAD_S) % EVERY_S
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(1.0, wait))
        except TimeoutError:
            pass
