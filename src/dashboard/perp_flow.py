"""Perpetual (Binance USD-M futures) trades and open interest for the TIM chart (display only).

Symbols: BTCUSDT, since 04.11.2026 XMRUSDT (Binance has no XMR spot market; Barti's choice) and,
since 11.11.2026, ETHUSDT and SOLUSDT (Uzi: layouts and indicators were empty on ETH/SOL, TIM collects
spot trades only for BTC).
Each symbol has its own ``PerpSpec`` (price level, bubble floor, check tolerance) and its own folder:
BTC keeps ``data/perp_flow/`` as before, every further symbol gets ``data/perp_flow/<SYMBOL>/``.
All symbols share one call budget (``CALLS_PER_MINUTE``), so a second symbol never raises the load
on Binance above what BTC alone used while catching up.

Mentor reads orderflow on the perp: its volume is 8-12x the spot volume and its delta can run
against the spot delta (Beirat 29.10.2026: +2534 BTC spot vs. -1844 BTC perp on 27.10.). TIM
stores spot trades in PostgreSQL; this module adds the perp side without touching that path:

- ``PerpFlow`` reads ``/fapi/v1/aggTrades`` by ``fromId``: every aggregate trade id follows the
  last one, so the record has no holes as long as the ids run on (the 48-h test of 29.10.2026:
  525,663 trades, 0 gaps, every full hour equal to Binance's 1h candle in volume and taker delta).
  Trades are aggregated at once into the footprint store's rows ``[bucket, level, bid, ask]``
  (5-minute buckets, 5 $ levels) plus large taker orders for the bubbles; no raw trade is kept.
- The rows are saved per UTC day under ``data/perp_flow/`` together with the next id. After a
  restart the runtime goes on from that id and catches up, so a restart leaves no gap either.
- The chart reads the last ``DAYS_KEPT`` days. Older day files are never deleted: they move to
  ``data/perp_flow/archive/`` and stay there as TIM's own orderflow history (04.11.2026).
- Once an hour the last full hours are compared with Binance's 1h perp candle (volume and taker
  buy volume). The result is shown on the chart, so a broken record cannot hide.
- ``open_interest`` reads the hourly open interest history and adds the Z-score over 7.5 days
  (180 hours), the window Mentor uses. Binance keeps only 30 days of it, so every new hour is
  appended to ``oi-<SYMBOL>-1h.jsonl`` in the symbol's folder and kept for good (``append_oi_archive``).
- ``open_interest_bybit`` adds the Bybit linear perp as a second venue for BTC (Issue #162, 09.11.2026):
  same hourly grid, own archive ``oi-<SYMBOL>-bybit-1h.jsonl``, shown per venue next to Binance.

Nothing here trades, writes a plan or changes a score. Public endpoints only, no key, no account.
"""

from __future__ import annotations

import gzip
import json
import math
import os
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

FAPI = "https://fapi.binance.com"
SYMBOL = "BTCUSDT"
TICK = 5.0  # same price level as the spot store (footprint_data.TICK_BY_SYMBOL)
BUCKET_SECONDS = 300
FINE_SECONDS = 60  # extra 1-minute rows for the last FINE_HOURS: footprint, delta and CVD on 1m/3m (Uzi "go 1m", 11.12.2026)
FINE_HOURS = 24
FINE_NAME = "fine.json.gz"  # 1-minute rows of the last FINE_HOURS, saved with the day files
DAYS_KEPT = 14
BATCH = 1000  # aggTrades per call (Binance maximum), request weight 20
BACKFILL_DAYS = 1  # a fresh start reads from 00:00 UTC of the previous day, so yesterday's profile is complete
CALLS_PER_MINUTE = 60  # all symbols together: 1200 of Binance's 2400 weight per minute at most
IDLE_SECONDS = 8.0  # pause after a call that brought less than a full batch (caught up); 2 s left a catching-up
# symbol only ~15 of the 60 calls a minute once three others were caught up (ETH 11.11.2026). The chart
# sees the store once a minute (SAVE_SECONDS), so 8 s costs no freshness; 1000 trades in 8 s still fit.
SAVE_SECONDS = 60
CHECK_HOURS = 3  # full hours compared with Binance's 1h candle on every check
CHECK_KEEP = 48
CHECK_TOLERANCE = 0.01  # BTC: Binance rounds the candle volume to 3 decimals
# An aggTrade carries the time of its first fill; Binance's candle counts every fill at its own time.
# A taker order that starts just before an hour boundary and runs over it is all in the earlier hour
# here (as in Binance's aggTrades archive) but split across both hours in the candle (checked against
# the archive of 30.10.2026: fills up to 84 ms after the boundary). Multi-fill aggTrades this close
# to a boundary widen the check of the two hours by their quantity, nothing else does.
EDGE_MS = 1000
EDGES_KEPT = 72
BUBBLE_MIN_USD = 100_000.0  # same floor as the spot bubbles (footprint_data.BUBBLE_MIN_USD)
BUBBLES_PER_DAY = 2000
OI_PERIOD = "1h"
OI_LIMIT = 500  # about 20 days of hourly open interest (Binance keeps 30 days)
OI_WINDOW = 180  # 7.5 days of hours: the Z-score window Mentor uses
OI_STALE_AFTER = timedelta(hours=3)
TIMEOUT_SECONDS = 15
MAX_BYTES = 8_000_000
SOURCE_TEMPLATE = "Binance USD-M Perp aggTrades ({symbol}, öffentlich, TIM-Sammler)"
OI_SOURCE_TEMPLATE = "Binance USD-M Open Interest ({symbol}, 1h, öffentlich)"
# Second venue for the open interest (Issue #162, 09.11.2026): Bybit linear perp, public V5 endpoint,
# same hourly grid. Shown per venue next to Binance; the Z-score stays on Binance (its history is longer).
BINANCE = "binance"
BYBIT = "bybit"
BYBIT_API = "https://api.bybit.com"
BYBIT_OI_LIMIT = 200  # Bybit's maximum per call: 200 hours, more than the 180-hour Z window
BYBIT_OI_SYMBOLS = ("BTCUSDT",)
BYBIT_OI_SOURCE_TEMPLATE = "Bybit Linear Open Interest ({symbol}, 1h, öffentlich)"
SOURCE = SOURCE_TEMPLATE.format(symbol=SYMBOL)
OI_SOURCE = OI_SOURCE_TEMPLATE.format(symbol=SYMBOL)
DATA_DIR = Path("data/perp_flow")
ARCHIVE_NAME = "archive"  # sub folder of the data folder: day files older than DAYS_KEPT


@dataclass(frozen=True, slots=True)
class PerpSpec:
    """What differs per symbol: price level of the footprint rows, bubble floor and check tolerance."""

    tick: float
    bubble_min_usd: float
    check_tolerance: float


SPECS: dict[str, PerpSpec] = {
    "BTCUSDT": PerpSpec(tick=TICK, bubble_min_usd=BUBBLE_MIN_USD, check_tolerance=CHECK_TOLERANCE),
    # XMR at ~600 $: 0.1 $ levels (BTC: 5 $ at ~100,000 $); a perp volume of a few hundred million $
    # a day, so taker orders from 10,000 $ are already large. Binance rounds the volume to 3 decimals.
    "XMRUSDT": PerpSpec(tick=0.1, bubble_min_usd=10_000.0, check_tolerance=0.01),
    # Same price levels as the spot store (footprint_data.TICK_BY_SYMBOL). ETH and SOL perps trade a few
    # billion $ a day, a fraction of BTC: lower bubble floors so large taker orders still show.
    "ETHUSDT": PerpSpec(tick=0.5, bubble_min_usd=50_000.0, check_tolerance=0.01),
    "SOLUSDT": PerpSpec(tick=0.05, bubble_min_usd=25_000.0, check_tolerance=0.01),
}
SYMBOLS = tuple(SPECS)


def symbol_directory(symbol: str, root: Path | str = DATA_DIR) -> Path:
    """BTC stays in the root folder (its files predate other symbols), every other symbol gets a sub folder."""
    return Path(root) if symbol == SYMBOL else Path(root) / symbol

Fetch = Callable[[str, Mapping[str, str]], Any]


class RateLimited(RuntimeError):
    """Binance answered 418/429: the caller waits before the next call."""


def fetch_json(path: str, params: Mapping[str, str]) -> Any:
    url = f"{FAPI}{path}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": "TIM-ControlCenter/1 (read-only)"})
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
            body = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        if error.code in (418, 429):
            raise RateLimited(f"binance http {error.code}") from error
        raise
    if len(body) > MAX_BYTES:
        raise ValueError("binance response too large")
    return json.loads(body)


def fetch_bybit_json(path: str, params: Mapping[str, str]) -> Any:
    """Public Bybit V5 call (no key). 403/429 is Bybit's rate limit answer."""
    url = f"{BYBIT_API}{path}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": "TIM-ControlCenter/1 (read-only)"})
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
            body = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        if error.code in (403, 429):
            raise RateLimited(f"bybit http {error.code}") from error
        raise
    if len(body) > MAX_BYTES:
        raise ValueError("bybit response too large")
    return json.loads(body)


def _day_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


def _day_start_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


class PerpFlow:
    """Gapless perp trade record, aggregated for the chart. Not thread-safe: one runner calls it."""

    def __init__(self, directory: Path | str = DATA_DIR, fetch: Fetch | None = None,
                 clock: Callable[[], float] | None = None, symbol: str = SYMBOL) -> None:
        self.directory = Path(directory)
        self.fetch = fetch or fetch_json
        self.clock = clock or time.time
        if symbol not in SPECS:
            raise ValueError(f"perp: no spec for {symbol}")
        self.symbol = symbol
        self.spec = SPECS[symbol]
        self.days: dict[str, dict[tuple[int, float], list[float]]] = {}
        self.bubbles: dict[str, list[list[float]]] = {}
        self.next_id: int | None = None
        self.segments: list[list[int]] = []  # [first_ms, last_ms] of each stretch read without a hole
        self.gaps: list[dict[str, Any]] = []
        self.unknown_side = 0  # trades whose "m" is not a real bool: not counted on either side (Paket B, #372)
        self.checks: list[dict[str, Any]] = []
        self.calls = 0
        self.updated_at: str | None = None
        self._dirty: set[str] = set()
        # Per day: the next id at the day file's last save. A crash between saving the day files and
        # state.json resumes from the older id; trades below a day's mark are in that file already.
        self.upto: dict[str, int] = {}
        self._order: list[float] | None = None  # running taker order [ms, side, quantity, notional]
        # Hour boundary (epoch seconds) -> [buy, sell] quantity of multi-fill aggTrades in the last EDGE_MS before it.
        self.edges: dict[int, list[float]] = {}
        self.fine: dict[tuple[int, float], list[float]] = {}  # (1-minute bucket, level) -> [bid, ask], last FINE_HOURS
        self.fine_upto = 0  # next id at the last save of the 1-minute rows: trades below it are in that file
        self._fine_dirty = False

    # --- persistence -------------------------------------------------------------------------

    def load(self) -> None:
        state_file = self.directory / "state.json"
        if not state_file.exists():
            return
        state = json.loads(state_file.read_text())
        if state.get("symbol") != self.symbol or float(state.get("tick", self.spec.tick)) != self.spec.tick:
            return
        self.next_id = state.get("next_id")
        self.segments = [list(map(int, s)) for s in state.get("segments") or []]
        self.gaps = list(state.get("gaps") or [])
        self.unknown_side = int(state.get("unknown_side") or 0)
        self.checks = list(state.get("checks") or [])
        self.edges = {int(k): [float(v[0]), float(v[1])] for k, v in (state.get("edges") or {}).items()}
        self.updated_at = state.get("updated_at")
        for path in sorted(self.directory.glob("perp-*.json.gz")):
            try:
                payload = json.loads(gzip.decompress(path.read_bytes()))
            except (OSError, ValueError):
                continue
            key = payload["day"]
            self.days[key] = {(int(b), float(lv)): [float(bid), float(ask)] for b, lv, bid, ask in payload["rows"]}
            self.bubbles[key] = [list(map(float, row)) for row in payload.get("bubbles") or []]
            self.upto[key] = int(payload.get("upto") or 0)
        fine_file = self.directory / FINE_NAME
        if fine_file.exists():
            try:
                payload = json.loads(gzip.decompress(fine_file.read_bytes()))
                self.fine = {(int(b), float(lv)): [float(bid), float(ask)] for b, lv, bid, ask in payload["rows"]}
                self.fine_upto = int(payload.get("upto") or 0)
            except (OSError, ValueError, KeyError, TypeError):
                self.fine, self.fine_upto = {}, 0

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for key in sorted(self._dirty):
            if key not in self.days:
                continue
            payload = {"day": key, "symbol": self.symbol, "tick": self.spec.tick, "bucket_seconds": BUCKET_SECONDS,
                       "rows": self.rows(key), "bubbles": self.bubbles.get(key, []), "upto": self.next_id}
            self._write(self.directory / f"perp-{key}.json.gz", gzip.compress(json.dumps(payload).encode()))
        self._dirty.clear()
        if self._fine_dirty:
            self.prune_fine()
            payload = {"symbol": self.symbol, "tick": self.spec.tick, "bucket_seconds": FINE_SECONDS,
                       "rows": self.fine_rows(), "upto": self.next_id}
            self._write(self.directory / FINE_NAME, gzip.compress(json.dumps(payload).encode()))
            self._fine_dirty = False
        kept = set(self.days)
        archive = self.directory / ARCHIVE_NAME
        for path in self.directory.glob("perp-*.json.gz"):
            if path.name[5:15] not in kept:
                # Out of the chart's window, but kept: TIM's own history is never deleted.
                archive.mkdir(parents=True, exist_ok=True)
                os.replace(path, archive / path.name)
        state = {"symbol": self.symbol, "tick": self.spec.tick, "next_id": self.next_id, "segments": self.segments,
                 "gaps": self.gaps[-50:], "checks": self.checks[-CHECK_KEEP:], "updated_at": self.updated_at,
                 "unknown_side": self.unknown_side,
                 "edges": {str(k): v for k, v in sorted(self.edges.items())[-EDGES_KEPT:]}}
        self._write(self.directory / "state.json", json.dumps(state).encode())

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    # --- collecting --------------------------------------------------------------------------

    def _first_id_from(self, start_ms: int) -> int | None:
        rows = self.fetch("/fapi/v1/aggTrades", {"symbol": self.symbol, "startTime": str(start_ms),
                                                 "endTime": str(start_ms + 3_600_000 - 1), "limit": "1"})
        self.calls += 1
        return int(rows[0]["a"]) if isinstance(rows, list) and rows else None

    def start_point(self) -> None:
        """Where to read from: the saved next id, or (fresh start or too old) 00:00 UTC of yesterday."""
        now_ms = int(self.clock() * 1000)
        oldest_ms = now_ms - (DAYS_KEPT - 1) * 86_400_000
        if self.next_id is not None and self.segments and self.segments[-1][1] >= oldest_ms:
            return
        day = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date() - timedelta(days=BACKFILL_DAYS)
        start_ms = _day_start_ms(day)
        first = None
        while first is None and start_ms < now_ms:
            first = self._first_id_from(start_ms)
            if first is None:
                start_ms += 3_600_000
        if first is None:
            raise ValueError("perp: no aggTrade found to start from")
        if self.next_id is not None:
            self.gaps.append({"after_id": self.next_id - 1, "resume_id": first, "at": datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).isoformat(),
                              "reason": "Stand zu alt, neu begonnen"})
        self.next_id = first
        self.segments.append([start_ms, start_ms])

    def step(self) -> int:
        """One call: the next ``BATCH`` trades from ``next_id``. Returns how many came."""
        if self.next_id is None:
            self.start_point()
        rows = self.fetch("/fapi/v1/aggTrades", {"symbol": self.symbol, "fromId": str(self.next_id), "limit": str(BATCH)})
        self.calls += 1
        if not isinstance(rows, list):
            raise ValueError("perp aggTrades: answer is not a list")
        for row in rows:
            self._add(row)
        if len(rows) < BATCH and self.segments:
            # Caught up: the record reaches up to now even when the market was quiet.
            self.segments[-1][1] = max(self.segments[-1][1], int(self.clock() * 1000) - 1000)
            self._flush_order()  # while catching up an order may go on in the next batch
        self.updated_at = datetime.fromtimestamp(self.clock(), tz=timezone.utc).isoformat()
        self.prune()
        return len(rows)

    def _add(self, row: Mapping[str, Any]) -> None:
        agg_id, price, quantity, ms = int(row["a"]), float(row["p"]), float(row["q"]), int(row["T"])
        maker = row.get("m")  # buyer is maker: the seller hit the bid; anything but a real bool is an unknown side
        if agg_id < self.next_id:
            return  # already counted (overlap after a restart)
        if agg_id > self.next_id:
            self.gaps.append({"after_id": self.next_id - 1, "resume_id": agg_id,
                              "at": datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(), "reason": "Id-Lücke bei Binance"})
            self.segments.append([ms, ms])
        if not self.segments:
            self.segments.append([ms, ms])
        self.next_id = agg_id + 1
        self.segments[-1][1] = max(self.segments[-1][1], ms)
        key = _day_key(ms)
        if agg_id < self.upto.get(key, 0):
            return  # counted in the saved day file already
        if not isinstance(maker, bool):
            self.unknown_side += 1  # id and time are counted above; the volume goes on neither side
            return
        seller_aggressive = maker
        bucket = ms // 1000 // BUCKET_SECONDS * BUCKET_SECONDS
        tick = self.spec.tick
        level = round(math.floor(price / tick + 1e-9) * tick, 8)  # 84.15 / 0.05 = 1682.999… stays on 84.15
        cell = self.days.setdefault(key, {}).setdefault((bucket, level), [0.0, 0.0])
        cell[0 if seller_aggressive else 1] += quantity
        self._dirty.add(key)
        if agg_id >= self.fine_upto:
            fine = self.fine.setdefault((ms // 1000 // FINE_SECONDS * FINE_SECONDS, level), [0.0, 0.0])
            fine[0 if seller_aggressive else 1] += quantity
            self._fine_dirty = True
        boundary = (ms // 3_600_000 + 1) * 3600
        if boundary * 1000 - ms <= EDGE_MS and row.get("f") != row.get("l"):
            edge = self.edges.setdefault(boundary, [0.0, 0.0])
            edge[1 if seller_aggressive else 0] += quantity
            if len(self.edges) > EDGES_KEPT:
                for old in sorted(self.edges)[:-EDGES_KEPT]:
                    del self.edges[old]
        side = -1.0 if seller_aggressive else 1.0
        if self._order and self._order[0] == ms and self._order[1] == side:
            self._order[2] += quantity
            self._order[3] += price * quantity
        else:
            self._flush_order()
            self._order = [float(ms), side, quantity, price * quantity]

    def _flush_order(self) -> None:
        """A finished taker order (same ms and side) above the floor becomes a bubble."""
        order, self._order = self._order, None
        if not order or order[3] < self.spec.bubble_min_usd:
            return
        ms, side, quantity, notional = order
        key = _day_key(int(ms))
        found = self.bubbles.setdefault(key, [])
        found.append([int(ms), round(notional / quantity, 8), round(quantity, 8), int(side)])
        if len(found) > 2 * BUBBLES_PER_DAY:
            found.sort(key=lambda b: b[1] * b[2], reverse=True)
            del found[BUBBLES_PER_DAY:]
            found.sort()
        self._dirty.add(key)

    def prune(self) -> None:
        today = datetime.fromtimestamp(self.clock(), tz=timezone.utc).date()
        oldest = (today - timedelta(days=DAYS_KEPT)).isoformat()
        for key in [k for k in self.days if k < oldest]:
            del self.days[key]
            self.bubbles.pop(key, None)
            self.upto.pop(key, None)
        oldest_ms = _day_start_ms(today - timedelta(days=DAYS_KEPT))
        self.segments = [s for s in self.segments if s[1] >= oldest_ms] or self.segments[-1:]

    # --- reading -----------------------------------------------------------------------------

    def prune_fine(self) -> None:
        oldest = int(self.clock()) - FINE_HOURS * 3600
        for cell in [c for c in self.fine if c[0] < oldest]:
            del self.fine[cell]

    def fine_rows(self) -> list[list[float]]:
        return [[b, lv, round(v[0], 6), round(v[1], 6)] for (b, lv), v in sorted(self.fine.items())]

    def rows(self, key: str) -> list[list[float]]:
        return [[b, lv, round(v[0], 6), round(v[1], 6)] for (b, lv), v in sorted(self.days.get(key, {}).items())]

    def covered(self, start_ms: int, end_ms: int) -> bool:
        return any(s[0] <= start_ms and s[1] >= end_ms - 1 for s in self.segments)

    def complete_days(self) -> dict[str, int]:
        result = {}
        for key in self.days:
            start = _day_start_ms(date.fromisoformat(key))
            if self.covered(start, start + 86_400_000):
                result[key] = int(self.clock())
        return result

    def store(self) -> dict[str, Any]:
        """Same shape as ``DashboardState.footprint`` (footprint_data.refresh), plus the record's health."""
        keys = sorted(self.days)
        bubbles = {k: sorted(sorted(self.bubbles.get(k, []), key=lambda b: b[1] * b[2], reverse=True)[:BUBBLES_PER_DAY]) for k in keys}
        self.prune_fine()
        return {"symbol": self.symbol, "market": "perp", "tick": self.spec.tick, "bucket_seconds": BUCKET_SECONDS,
                "fine_seconds": FINE_SECONDS, "fine": self.fine_rows(),
                "source": SOURCE_TEMPLATE.format(symbol=self.symbol),
                "updated_at": self.updated_at, "days": {k: self.rows(k) for k in keys}, "bubbles": bubbles,
                "bubble_min_usd": self.spec.bubble_min_usd, "complete": self.complete_days(), "health": self.health()}

    def health(self) -> dict[str, Any]:
        checked = [c for c in self.checks if c.get("ok") is not None]
        since = self.segments[0][0] if self.segments else None
        return {"since": datetime.fromtimestamp(since / 1000, tz=timezone.utc).isoformat() if since else None,
                "next_id": self.next_id, "gaps": len(self.gaps), "last_gap": self.gaps[-1] if self.gaps else None,
                "unknown_side": self.unknown_side,
                "checks": len(checked), "checks_ok": sum(1 for c in checked if c["ok"]), "last_check": checked[-1] if checked else None,
                "failed_hours": [c["hour"] for c in checked if not c["ok"]][-10:],
                "calls": self.calls}

    def hour_totals(self, hour_start: int) -> tuple[float, float]:
        """Volume and taker buy volume of one hour (epoch seconds) from the stored rows."""
        key = datetime.fromtimestamp(hour_start, tz=timezone.utc).date().isoformat()
        volume = buy = 0.0
        for (bucket, _), (bid, ask) in self.days.get(key, {}).items():
            if hour_start <= bucket < hour_start + 3600:
                volume += bid + ask
                buy += ask
        return volume, buy

    def check(self) -> list[dict[str, Any]]:
        """Compare the last full, completely read hours with Binance's 1h perp candle."""
        now = int(self.clock())
        last_full = now // 3600 * 3600 - 3600
        done = {c["hour"] for c in self.checks}
        wanted = [h for h in range(last_full - (CHECK_HOURS - 1) * 3600, last_full + 1, 3600)
                  if self.covered(h * 1000, (h + 3600) * 1000)
                  and datetime.fromtimestamp(h, tz=timezone.utc).isoformat() not in done]
        if not wanted:
            return []
        candles = self.fetch("/fapi/v1/klines", {"symbol": self.symbol, "interval": "1h", "startTime": str(wanted[0] * 1000),
                                                 "endTime": str(wanted[-1] * 1000 + 3_599_999), "limit": str(len(wanted) + 1)})
        self.calls += 1
        by_time = {int(row[0]) // 1000: row for row in candles if isinstance(row, list) and len(row) > 9}
        results = []
        for hour in wanted:
            if hour not in by_time:
                continue
            volume, buy = self.hour_totals(hour)
            k_volume, k_buy = float(by_time[hour][5]), float(by_time[hour][9])
            delta, k_delta = 2 * buy - volume, 2 * k_buy - k_volume
            tolerance = self.spec.check_tolerance
            exact = abs(volume - k_volume) <= tolerance and abs(delta - k_delta) <= 2 * tolerance
            out_buy, out_sell = self.edges.get(hour + 3600, [0.0, 0.0])  # tails Binance moves into the next hour
            in_buy, in_sell = self.edges.get(hour, [0.0, 0.0])  # tails Binance moves in from the previous hour
            edge = out_buy + out_sell + in_buy + in_sell
            # Binance volume = ours - moved out + moved in; its delta moves by -(out buy - out sell) + (in buy - in sell).
            ok = exact or (edge > 0
                           and volume - out_buy - out_sell - tolerance <= k_volume <= volume + in_buy + in_sell + tolerance
                           and -out_buy - in_sell - 2 * tolerance <= k_delta - delta <= out_sell + in_buy + 2 * tolerance)
            item = {"hour": datetime.fromtimestamp(hour, tz=timezone.utc).isoformat(), "volume": round(volume, 3),
                    "binance_volume": k_volume, "delta": round(delta, 3), "binance_delta": round(k_delta, 3), "ok": ok}
            if ok and not exact:
                item["edge"] = round(edge, 3)  # equal once orders running over the hour boundary are counted
            results.append(item)
        self.checks = (self.checks + results)[-CHECK_KEEP:]
        return results


def zscores(values: Sequence[float], window: int = OI_WINDOW) -> list[float | None]:
    """Rolling Z-score: (value - mean) / standard deviation of the last ``window`` values, itself included."""
    result: list[float | None] = []
    for index in range(len(values)):
        if index + 1 < window:
            result.append(None)
            continue
        part = values[index + 1 - window:index + 1]
        spread = statistics.pstdev(part)
        result.append(round((values[index] - statistics.fmean(part)) / spread, 3) if spread > 0 else 0.0)
    return result


def open_interest(fetch: Fetch | None = None, symbol: str = SYMBOL, now: datetime | None = None) -> dict[str, Any]:
    """Hourly open interest (coins and USD) of the last ~20 days with its 7.5-day Z-score."""
    fetch = fetch or fetch_json
    rows = fetch("/futures/data/openInterestHist", {"symbol": symbol, "period": OI_PERIOD, "limit": str(OI_LIMIT)})
    if not isinstance(rows, list):
        raise ValueError("open interest: answer is not a list")
    points = []
    for row in rows:
        try:
            points.append((int(row["timestamp"]) // 1000, float(row["sumOpenInterest"]), float(row["sumOpenInterestValue"])))
        except (KeyError, TypeError, ValueError):
            continue
    points.sort()
    if len(points) < 2:
        raise ValueError("open interest: fewer than two points")
    scores = zscores([p[1] for p in points])
    return {"symbol": symbol, "venue": BINANCE, "period": OI_PERIOD, "window_hours": OI_WINDOW,
            "source": OI_SOURCE_TEMPLATE.format(symbol=symbol),
            "as_of": (now or datetime.now(timezone.utc)).isoformat(),
            "points": [[t, round(oi, 3), round(usd, 0)] for t, oi, usd in points],
            "z": [[p[0], z] for p, z in zip(points, scores) if z is not None]}


def open_interest_bybit(fetch: Fetch | None = None, symbol: str = SYMBOL, now: datetime | None = None) -> dict[str, Any]:
    """Hourly open interest of the Bybit linear perp (coins), newest 200 hours, same shape as ``open_interest``.

    ``/v5/market/open-interest`` answers newest first; ``openInterest`` is in the base coin for USDT
    perps. Bybit gives no USD value here, so the third column is ``None``. The Z-score is computed
    too, so the snapshot can stand alone; the chart shows the Binance Z-score only.
    """
    fetch = fetch or fetch_bybit_json
    answer = fetch("/v5/market/open-interest", {"category": "linear", "symbol": symbol, "intervalTime": OI_PERIOD,
                                                 "limit": str(BYBIT_OI_LIMIT)})
    if not isinstance(answer, Mapping) or answer.get("retCode") != 0:
        raise ValueError(f"bybit open interest: {answer.get('retMsg') if isinstance(answer, Mapping) else 'no object'}")
    rows = (answer.get("result") or {}).get("list")
    if not isinstance(rows, list):
        raise ValueError("bybit open interest: result.list missing")
    points = []
    for row in rows:
        try:
            points.append((int(row["timestamp"]) // 1000, float(row["openInterest"])))
        except (KeyError, TypeError, ValueError):
            continue
    points.sort()
    if len(points) < 2:
        raise ValueError("bybit open interest: fewer than two points")
    scores = zscores([p[1] for p in points])
    return {"symbol": symbol, "venue": BYBIT, "period": OI_PERIOD, "window_hours": OI_WINDOW,
            "source": BYBIT_OI_SOURCE_TEMPLATE.format(symbol=symbol),
            "as_of": (now or datetime.now(timezone.utc)).isoformat(),
            "points": [[t, round(oi, 3), None] for t, oi in points],
            "z": [[p[0], z] for p, z in zip(points, scores) if z is not None]}


def oi_chart(snapshot: Mapping[str, Any] | None, first_time: int, now: datetime | None = None) -> dict[str, Any] | None:
    """The part of the open interest the chart shows: from one hour before the first candle on.

    ``venues`` lists Binance first and every fresh second venue found under ``snapshot["venues"]``
    (``chart_inputs`` puts them there), each with its own points and last value; ``total_last`` adds
    the last values of the venues shown. The Z-score stays the Binance one.
    """
    if not snapshot or not snapshot.get("points"):
        return None
    now = now or datetime.now(timezone.utc)
    stale = now - datetime.fromisoformat(str(snapshot["as_of"])) > OI_STALE_AFTER
    start = first_time - 3600
    last_z = snapshot["z"][-1][1] if snapshot.get("z") else None
    venues = [{"venue": snapshot.get("venue", BINANCE), "points": [[t, oi] for t, oi, _ in snapshot["points"] if t >= start],
               "last": snapshot["points"][-1][1], "as_of": snapshot["as_of"], "source": snapshot.get("source")}]
    for name, other in sorted((snapshot.get("venues") or {}).items()):
        if not other or not other.get("points") or now - datetime.fromisoformat(str(other["as_of"])) > OI_STALE_AFTER:
            continue
        venues.append({"venue": name, "points": [[t, oi] for t, oi, _ in other["points"] if t >= start],
                       "last": other["points"][-1][1], "as_of": other["as_of"], "source": other.get("source")})
    return {"points": venues[0]["points"], "z": [p for p in snapshot.get("z") or [] if p[0] >= start],
            "last": snapshot["points"][-1][1], "last_usd": snapshot["points"][-1][2], "last_z": last_z,
            "window_hours": snapshot.get("window_hours", OI_WINDOW), "as_of": snapshot["as_of"], "stale": stale, "source": snapshot.get("source"),
            "venues": venues, "total_last": round(sum(v["last"] for v in venues), 3)}


def oi_archive_path(directory: Path | str = DATA_DIR, symbol: str = SYMBOL, venue: str = BINANCE) -> Path:
    suffix = "" if venue == BINANCE else f"-{venue}"
    return Path(directory) / f"oi-{symbol}{suffix}-{OI_PERIOD}.jsonl"


def append_oi_archive(snapshot: Mapping[str, Any], path: Path) -> int:
    """Append the hours of ``snapshot`` newer than the file's last line. Returns how many were added.

    One JSON line per hour: ``{"t": epoch seconds, "oi": BTC, "oi_usd": USD}``. Binance keeps 30 days
    of this history; the file keeps all of it from the first run on.
    """
    last = None
    if path.exists():
        with path.open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 4096))
            for line in reversed(handle.read().decode("utf-8", "replace").splitlines()):
                try:
                    last = int(json.loads(line)["t"])
                    break
                except (ValueError, KeyError, TypeError):
                    continue
    lines = [json.dumps({"t": int(t), "oi": oi, "oi_usd": usd}, sort_keys=True)
             for t, oi, usd in snapshot.get("points") or [] if last is None or int(t) > last]
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return len(lines)


def _venue_key(symbol: str, venue: str) -> str:
    return symbol if venue == BINANCE else f"{symbol}@{venue}"


def publish(state: Any, symbol: str, *, store: Mapping[str, Any] | None = None, oi: Mapping[str, Any] | None = None,
            venue: str = BINANCE) -> None:
    """Put a symbol's store / open interest on the dashboard state (caller holds ``state.lock``).

    ``state.perp_flows`` / ``state.open_interests`` hold every symbol; ``state.perp_flow`` and
    ``state.open_interest`` keep BTC (Binance) as before. A second venue's open interest sits under
    ``"<symbol>@<venue>"`` and is merged into the Binance snapshot by ``chart_inputs``.
    """
    if store is not None:
        flows = dict(getattr(state, "perp_flows", None) or {})
        flows[symbol] = store
        state.perp_flows = flows
        if symbol == SYMBOL:
            state.perp_flow = store
    if oi is not None:
        interests = dict(getattr(state, "open_interests", None) or {})
        interests[_venue_key(symbol, venue)] = oi
        state.open_interests = interests
        if symbol == SYMBOL and venue == BINANCE:
            state.open_interest = oi


def chart_inputs(state: Any, symbol: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Perp store and open interest for one chart request (caller holds ``state.lock``).

    The open interest is the Binance snapshot with every other venue's snapshot under ``"venues"``.
    """
    flows = getattr(state, "perp_flows", None) or {}
    interests = getattr(state, "open_interests", None) or {}
    if symbol in flows or symbol in interests:
        store, oi = dict(flows.get(symbol) or {}), dict(interests.get(symbol) or {})
    else:
        store, oi = dict(getattr(state, "perp_flow", None) or {}), dict(getattr(state, "open_interest", None) or {})
        symbol = oi.get("symbol") or SYMBOL
    others = {key.split("@", 1)[1]: value for key, value in interests.items() if key.startswith(f"{symbol}@") and value}
    if oi and others:
        oi["venues"] = others
    return store, oi


class _Runner:
    """Timers of one symbol inside the shared loop."""

    def __init__(self, flow: PerpFlow) -> None:
        self.flow = flow
        self.due = 0.0  # monotonic time of the next aggTrades call
        self.last_save = self.last_check = self.last_oi = 0.0
        self.published = False


async def run(state: Any, stop: Any, directory: Path | str = DATA_DIR, log: Any = None,
              flow: PerpFlow | None = None, oi_fetch: Fetch | None = None,
              flows: Sequence[PerpFlow] | None = None, bybit_fetch: Fetch | None = None) -> None:
    """Runtime loop (main.py): collect, check, save and publish every symbol (``publish``).

    One call at a time for all symbols together, at most ``CALLS_PER_MINUTE``: a symbol that is
    caught up waits ``IDLE_SECONDS`` before its next call, one that is catching up takes the next
    free slot. Display only, never on TIM's ingestion path: every failure is logged and retried later.
    """
    import asyncio

    if flows is None:
        flows = [flow] if flow is not None else [PerpFlow(symbol_directory(s, directory), symbol=s) for s in SYMBOLS]
    runners = [_Runner(f) for f in flows]
    for runner in runners:
        try:
            await asyncio.to_thread(runner.flow.load)
        except Exception as error:  # noqa: BLE001 - a broken file means a fresh start, not a stopped runtime
            if log:
                log.warning("perp flow %s: saved state unreadable, starting fresh: %s: %s",
                            runner.flow.symbol, type(error).__name__, error)
    slot = 60.0 / CALLS_PER_MINUTE
    turn = 0
    while not stop.is_set():
        now_mono = time.monotonic()
        ready = [r for r in runners if r.due <= now_mono]
        if ready:
            runner = min(ready, key=lambda r: (r.due, (runners.index(r) - turn) % len(runners)))
            turn = (runners.index(runner) + 1) % len(runners)
            if await _turn(runner, state, log, oi_fetch, slot, bybit_fetch):
                # Binance limits per IP: every symbol waits, not only the one that hit the limit.
                for other in runners:
                    other.due = max(other.due, runner.due)
            wait = slot
        else:
            wait = min(r.due for r in runners) - now_mono
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(wait, 0.0))
        except TimeoutError:
            pass
    for runner in runners:
        try:
            await asyncio.to_thread(runner.flow.save)
        except Exception:  # noqa: BLE001
            pass


async def _turn(runner: _Runner, state: Any, log: Any, oi_fetch: Fetch | None, slot: float,
                bybit_fetch: Fetch | None = None) -> bool:
    """One aggTrades call for one symbol, plus its due check, save, publish and open interest.

    Returns True when Binance answered with its rate limit.
    """
    import asyncio

    flow = runner.flow
    pause = slot
    limited = False
    try:
        if await asyncio.to_thread(flow.step) < BATCH:
            pause = IDLE_SECONDS
            if not runner.published:
                runner.last_save = 0.0  # caught up for the first time: show it at once
        now = flow.clock()
        if now - runner.last_check >= 600:
            runner.last_check = now
            await asyncio.to_thread(flow.check)
        if now - runner.last_save >= SAVE_SECONDS:
            runner.last_save = now
            await asyncio.to_thread(flow.save)
            snapshot = await asyncio.to_thread(flow.store)
            with state.lock:
                publish(state, flow.symbol, store=snapshot)
            runner.published = runner.published or pause == IDLE_SECONDS
    except asyncio.CancelledError:
        raise
    except RateLimited as error:
        pause, limited = 60.0, True
        if log:
            log.warning("perp flow %s: %s, waiting 60 s", flow.symbol, error)
    except Exception as error:  # noqa: BLE001 - chart data must not stop the runtime
        pause = 30.0
        if log:
            log.warning("perp flow %s failed: %s: %s", flow.symbol, type(error).__name__, error)
    if flow.clock() - runner.last_oi >= 300:
        runner.last_oi = flow.clock()
        try:
            snapshot = await asyncio.to_thread(open_interest, oi_fetch, flow.symbol)
            with state.lock:
                publish(state, flow.symbol, oi=snapshot)
            await asyncio.to_thread(append_oi_archive, snapshot, oi_archive_path(flow.directory, flow.symbol))
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            if log:
                log.warning("open interest %s refresh failed: %s: %s", flow.symbol, type(error).__name__, error)
        if flow.symbol in BYBIT_OI_SYMBOLS:
            try:
                snapshot = await asyncio.to_thread(open_interest_bybit, bybit_fetch, flow.symbol)
                with state.lock:
                    publish(state, flow.symbol, oi=snapshot, venue=BYBIT)
                await asyncio.to_thread(append_oi_archive, snapshot, oi_archive_path(flow.directory, flow.symbol, BYBIT))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the second venue never stops the first
                if log:
                    log.warning("open interest %s bybit refresh failed: %s: %s", flow.symbol, type(error).__name__, error)
    runner.due = time.monotonic() + pause
    return limited
