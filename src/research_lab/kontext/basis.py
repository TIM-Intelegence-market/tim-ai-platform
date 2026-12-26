"""Hourly BTC picture ("Basis") from everything TIM records: five fixed questions, one row per hour, description only.

    1 bewegung    how much does it move          realised volatility, range, DVOL
    2 umsatz      how much is traded             spot, perp and options turnover
    3 druck       who is pressing                taker delta spot, perp and options, Coinbase premium
    4 positionen  who is positioned              open interest, funding, liquidations
    5 hindernisse where are obstacles            standing order book walls, depth, gamma levels, volume profile

Every number carries its rank against the last 30 days, the time it stands for and its age. All 24 h numbers end at the
last full hour, so a row can be recomputed from the raw files; order book, gamma and DVOL are the last state received.
Nothing received after ``now`` is read. A number that cannot be proven complete is missing with a reason, never
estimated; a rank from less than 20 days is marked ``kurz``, from less than 7 days it is not given.

No direction, no vote, no score: this row must not be used as a signal. Spot turnover and settled funding come from
Binance's public REST API (one call each); all other inputs are TIM's own files.

A run reads only what is new: extracts of finished files and reading points of the order book are kept in
``<root>/basis-cache`` (``zwischenspeicher``). A run that takes longer than its limit stops reading, the numbers still open are
missing with that reason; an hour without any run gets a row that says so.

    python -m src.research_lab.kontext basis --root ~/Documents/TIM/marktdaten/kontext --tim-data ~/TIM-live/data
"""
from __future__ import annotations

import fcntl
import gzip
import json
import math
import signal
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from src.dashboard.footprint_data import profile_from_rows
from src.research_lab.bitunix import recorder
from src.research_lab.bitunix.recorder import read_segment
from src.research_lab.kontext import lage, quellen, zwischenspeicher
from src.research_lab.liquidations import events as liq_events
from src.research_lab.liquidations import store as liq_store
from src.research_lab.options_flow import contract, features
from src.research_lab.options_flow.features import direction
from src.research_lab.orderbook import walls as wall_rules

VERSION = "1.0.0"
SYMBOL = "BTCUSDT"
HOUR = 3600
WINDOW = 24            # hours per value
HISTORY = 30 * 24      # hours the rank looks back
FULL_SHARE = 2 / 3     # below 20 of 30 days the rank is marked "kurz" ...
MIN_SHARE = 7 / 30     # ... and below 7 days there is none
MIN_COVERAGE = 0.95    # share of a 24 h window a stream recorder must have been connected
MAX_AGE_S = 2 * HOUR   # an older state is missing, not shown as current
SILENCE_S = 1800       # options: no trade for this long counts as not recorded
PAIR_S = 300           # the two prices of the Coinbase premium must be this close in time and this fresh
OBSERVED_S = 3600      # the 1 % depth needs this long to fill: a snapshot reaches only about 0.25 % per side
DEPTH_PCT = 0.01
OWN = ("tiefe_kauf", "tiefe_verkauf", "tiefe_ueberhang", "coinbase_aufschlag")  # ranked against earlier rows of this file
QUESTIONS = ("bewegung", "umsatz", "druck", "positionen", "hindernisse")
SPOT_URL = "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=1000&endTime={end}"
FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=100&endTime={end}"
OPTIONS_DIRS = (Path("/Users/Shared/TIM-daten/options-flow/rec"), Path("~/Documents/TIM/options-flow/rec"))
BOOK_ROOT = Path("/Users/Shared/TIM-daten/orderbook/binance")

LIMIT_S = 600          # a run may take this long, then it stops reading
REPEAT_S = 30          # ... and is reminded this often if something still holds it up
POINT_S = 600          # reading points of the order book are kept this far apart
MARGIN_MS = 60_000     # rows are written almost in order of receipt; a reading point must be this much older than needed
SKIPPED_DAYS = 7       # hours without a run are named at most this far back

RULES = zwischenspeicher.rules(__file__, liq_events.__file__, liq_store.__file__, contract.__file__, features.__file__, recorder.__file__)
CHECK_BYTES = 64       # compressed bytes before a reading point that must still be the same

Fetch = Callable[[str], Any]
Hourly = dict[int, float]  # start of the hour (epoch seconds) -> value of that hour


class Missing(ValueError):
    """An input is not there or not proven complete; the text is the reason shown."""


class TimeUp(BaseException):
    """The run has reached its limit. Not an ``Exception``: the readers skip odd rows and must not swallow this."""


TIME_UP = "Zeitgrenze des Laufs erreicht"


@dataclass(frozen=True)
class Sources:
    """Where the inputs lie. ``root`` is the context recorder's folder, the row is written below it."""

    root: Path
    tim_data: Path
    options_dirs: tuple[Path, ...] = OPTIONS_DIRS
    book_root: Path = BOOK_ROOT
    liquidations: Path | None = None

    @property
    def cache(self) -> Path:
        return self.root / "basis-cache"


def fetch_json(url: str) -> Any:  # pragma: no cover - network
    with urlopen(Request(url, headers={"User-Agent": "TIM-Kontext/1 (read-only)"}), timeout=20) as response:
        return json.load(response)


# --- pure rules ------------------------------------------------------------------------------


def rank(value: float, history: Sequence[float], expected: int) -> tuple[float | None, bool]:
    """Percent of ``history`` below ``value`` (ties count half) and whether the history is short."""
    n = len(history)
    if n < expected * MIN_SHARE:
        return None, True
    below = sum(1 for h in history if h < value) + sum(0.5 for h in history if h == value)
    return round(100 * below / n, 1), n < expected * FULL_SHARE


def word(percent: float | None) -> str | None:
    if percent is None:
        return None
    for limit, name in ((10, "sehr niedrig"), (25, "niedrig"), (75, "normal"), (90, "hoch")):
        if percent < limit:
            return name
    return "sehr hoch"


def rolling(hours: Hourly, end: int, known: Callable[[int], bool] | None = None) -> float | None:
    """Sum of the 24 hours before ``end``; ``None`` if one of them is missing or ``known(end)`` says no."""
    values = [hours.get(end - k * HOUR) for k in range(1, WINDOW + 1)]
    if any(v is None for v in values) or (known is not None and not known(end)):
        return None
    return math.fsum(values)  # type: ignore[arg-type]


def history_of(value_at: Callable[[int], float | None], end: int, hours: int = HISTORY) -> list[float]:
    """The same number at every full hour of the 30 days before ``end`` (``end`` itself is not part of it)."""
    return [v for v in (value_at(end - k * HOUR) for k in range(1, hours + 1)) if v is not None]


def number(name: str, value: float, unit: str, as_of: float, now: datetime, history: Sequence[float] | None = None,
           expected: int = HISTORY, digits: int = 2, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "wert": round(value, digits), "einheit": unit,
                           "stand": datetime.fromtimestamp(as_of, timezone.utc).isoformat(),
                           "alter_min": round((now.timestamp() - as_of) / 60, 1), **extra}
    if history is not None:
        percent, short = rank(value, history, expected)
        out.update(rang=percent, wort=word(percent), vergleichswerte=len(history), kurz=short)
    return out


def missing(name: str, reason: str) -> dict[str, Any]:
    return {"name": name, "wert": None, "fehlt": reason}


def covered_share(gaps: Iterable[tuple[float, float]], start: float, end: float) -> float:
    """Share of ``[start, end)`` outside the given gaps (overlapping gaps count once)."""
    lost, cursor = 0.0, start
    for lo, hi in sorted(gaps):
        lo, hi = max(lo, cursor), min(hi, end)
        if hi > lo:
            lost += hi - lo
            cursor = hi
    return 1 - lost / (end - start)


# --- readers ---------------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Objects of a JSON-lines file; a line cut off by a crash is skipped."""
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def points(rows: Iterable[Any], read: Callable[[Any], tuple[float, float]]) -> dict[int, float]:
    """Time (epoch seconds) -> number; a row that does not have the expected shape is skipped, it is no value."""
    out: dict[int, float] = {}
    for row in rows:
        try:
            t, value = read(row)
            t, value = int(t), float(value)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isfinite(value):
            out[t] = value
    return out


def _days(first: int, end: int) -> list[str]:
    day, last = datetime.fromtimestamp(first, timezone.utc).date(), datetime.fromtimestamp(end, timezone.utc).date()
    return [(day + timedelta(days=i)).isoformat() for i in range((last - day).days + 1)]


@dataclass(frozen=True)
class Spot:
    close: Hourly
    high: Hourly
    low: Hourly
    volume: Hourly
    delta: Hourly

    def volatility(self, end: int) -> float | None:
        """Realised volatility of the 24 h before ``end`` in percent: root of the summed squared hourly log returns."""
        closes = [self.close.get(end - k * HOUR) for k in range(1, WINDOW + 2)]
        if any(c is None for c in closes):
            return None
        return 100 * math.sqrt(math.fsum(math.log(a / b) ** 2 for a, b in pairwise(closes)))  # type: ignore[operator]

    def range_pct(self, end: int) -> float | None:
        hours = [end - k * HOUR for k in range(1, WINDOW + 1)]
        if any(h not in self.high for h in hours):
            return None
        low = min(self.low[h] for h in hours)
        return 100 * (max(self.high[h] for h in hours) - low) / low


def read_spot(fetch: Fetch, end: int) -> Spot:
    rows = fetch(SPOT_URL.format(end=end * 1000 - 1))
    out = Spot({}, {}, {}, {}, {})
    for row in rows if isinstance(rows, list) else []:
        t = int(row[0]) // 1000
        if t + HOUR > end:
            continue  # not closed at the evaluated hour
        total, buy = float(row[7]), float(row[10])
        out.close[t], out.high[t], out.low[t] = float(row[4]), float(row[2]), float(row[3])
        out.volume[t], out.delta[t] = total, 2 * buy - total
    if end - HOUR not in out.close:
        raise Missing("Spot-Kerze der letzten Stunde fehlt")
    return out


@dataclass(frozen=True)
class Perp:
    volume: Hourly
    delta: Hourly
    window_rows: list[list[float]]  # 5-minute rows of the last 24 h, for the volume profile
    tick: float
    segments: list[list[int]]       # stretches read without a hole, in ms

    def known(self, end: int) -> bool:
        start_ms, end_ms = (end - WINDOW * HOUR) * 1000, end * 1000
        hours = all(end - k * HOUR in self.volume for k in range(1, WINDOW + 1))
        return hours and any(s[0] <= start_ms and s[1] >= end_ms - 1 for s in self.segments)


def _perp_hours(path: Path, tick: float) -> list[list[float]]:
    """Per hour of one day file: start, turnover, taker delta."""
    hours: dict[int, list[float]] = {}
    for bucket, level, sold, bought in json.loads(gzip.decompress(path.read_bytes()))["rows"]:
        price, sums = level + tick / 2, hours.setdefault(int(bucket // HOUR * HOUR), [0.0, 0.0])
        sums[0] += (sold + bought) * price
        sums[1] += (bought - sold) * price
    return [[hour, *sums] for hour, sums in hours.items()]


def read_perp(folder: Path, end: int, cache: Path | None = None) -> Perp:
    first = end - (HISTORY + WINDOW) * HOUR
    state = json.loads((folder / "state.json").read_text())
    volume: Hourly = {}
    delta: Hourly = {}
    window: list[list[float]] = []
    tick = float(state["tick"])
    for day in _days(first, end):
        name = f"perp-{day}.json.gz"
        path = next((p for p in (folder / name, folder / "archive" / name) if p.exists()), None)
        if path is None:
            continue
        for hour, total, pressure in zwischenspeicher.cached(cache, f"perp-{tick:g}", path, lambda p: _perp_hours(p, tick), RULES):
            if first <= hour < end:
                volume[hour], delta[hour] = total, pressure
        if day in _days(end - WINDOW * HOUR, end):
            rows = json.loads(gzip.decompress(path.read_bytes()))["rows"]
            window += [list(r) for r in rows if end - WINDOW * HOUR <= r[0] < end]
    for check in state.get("checks") or []:
        if check.get("ok") is False:  # Binance's own hourly candle disagreed: this hour is not proven
            bad = int(datetime.fromisoformat(check["hour"]).timestamp())
            volume.pop(bad, None)
            delta.pop(bad, None)
    return Perp(volume, delta, window, tick, [list(map(int, s)) for s in state.get("segments") or []])


@dataclass(frozen=True)
class Options:
    premium: Hourly
    delta: Hourly
    gaps: list[tuple[float, float]]
    first: float

    def known(self, end: int) -> bool:
        return self.first <= end - WINDOW * HOUR and self.coverage(end) >= MIN_COVERAGE

    def coverage(self, end: int) -> float:
        return covered_share(self.gaps, end - WINDOW * HOUR, end)


def _option_segments(dirs: Sequence[Path], stream: str, first: int) -> list[Path]:
    oldest = _days(first - 86_400, first)[0]
    return [p for d in dirs for p in contract.segments(d.expanduser(), "BTC", stream) if p.name[:10] >= oldest]


def _trades(path: Path) -> dict[str, list[list[Any]]]:
    """One segment: trades as [id, exchange ms, received ms, premium, signed premium or None], and the recorder's gaps."""
    gaps: list[list[Any]] = []
    trades: list[list[Any]] = []
    for row in read_segment(path)[0]:
        if row.get("kind") == "gap" and row.get("from_ms") and row.get("to_ms"):
            gaps.append([row["from_ms"], row["to_ms"]])
        if row.get("kind") != "trade":
            continue
        try:
            trade = contract.normalize_trade(row["raw"], int(row["recv_ms"]))
        except (contract.Rejected, KeyError, TypeError, ValueError):
            continue
        signed = None if trade["block"] or trade["liquidation"] else direction(trade) * trade["premium_usd"]
        trades.append([trade["trade_id"], trade["ts_ms"], row["recv_ms"], trade["premium_usd"], signed])
    return {"gaps": gaps, "trades": trades}


def read_options(dirs: Sequence[Path], end: int, now: datetime, cache: Path | None = None) -> Options:
    """Premium per hour. Blocks and liquidations count as turnover but not as pressure: they are no opinion of a taker."""
    first, now_ms = end - (HISTORY + WINDOW) * HOUR, now.timestamp() * 1000
    premium: Hourly = {}
    delta: Hourly = {}
    gaps: list[tuple[float, float]] = []
    seen: set[str] = set()
    times: list[float] = []
    for path in _option_segments(dirs, "TRADES", first):
        found = zwischenspeicher.cached(cache, "optionen", path, _trades, RULES)
        gaps += [(lo / 1000, hi / 1000) for lo, hi in found["gaps"]]
        for trade_id, ts_ms, recv_ms, usd, signed in found["trades"]:
            if recv_ms > now_ms or trade_id in seen:
                continue
            seen.add(trade_id)
            t = ts_ms / 1000
            times.append(t)
            if not first <= t < end:
                continue
            hour = int(t // HOUR * HOUR)
            premium[hour] = premium.get(hour, 0.0) + usd
            if signed is not None:
                delta[hour] = delta.get(hour, 0.0) + signed
    if not times:
        raise Missing("keine Options-Trades aufgenommen")
    times.sort()
    if times[-1] < end:  # only a trade after the full hour proves that the hour was recorded to its end
        raise Missing("Options-Aufnahme reicht nicht bis zur vollen Stunde")
    gaps += [(a, b) for a, b in pairwise(times) if b - a > SILENCE_S]
    oldest = times[0]
    for hour in range(int(oldest // HOUR * HOUR), end, HOUR):  # an hour without a trade inside the recording is a zero
        premium.setdefault(hour, 0.0)
        delta.setdefault(hour, 0.0)
    return Options(premium, delta, gaps, oldest)


def _dvol_candles(path: Path) -> list[list[float]]:
    """One segment: [received ms, start of the closed minute, close]; an answer that repeats a known value is left out."""
    out: list[list[float]] = []
    known: dict[int, float] = {}
    for row in read_segment(path)[0]:
        recv = row.get("recv_ms")
        if row.get("kind") != "dvol" or not isinstance(recv, (int, float)):
            continue
        for t, v in points((row.get("result") or {}).get("data") or [], lambda c: (c[0] // 1000, c[4])).items():
            if (t + 60) * 1000 <= recv and known.get(t) != v:  # the running candle may still change
                known[t] = v
                out.append([recv, t, v])
    return out


def read_dvol(dirs: Sequence[Path], end: int, now: datetime, cache: Path | None = None) -> dict[int, float]:
    """Start of each closed one-minute DVOL candle (epoch seconds) -> close."""
    first, now_ms = end - HISTORY * HOUR, now.timestamp() * 1000
    out: dict[int, float] = {}
    for path in _option_segments(dirs, "DVOL", first):
        out.update((t, v) for recv, t, v in zwischenspeicher.cached(cache, "dvol", path, _dvol_candles, RULES) if recv <= now_ms)
    return out


@dataclass(frozen=True)
class Liquidations:
    long: Hourly
    short: Hourly
    connected: Hourly  # share of the hour the recorder was connected, worst venue

    def known(self, end: int) -> bool:
        return self.coverage(end) >= MIN_COVERAGE

    def coverage(self, end: int) -> float:
        return sum(self.connected.get(end - k * HOUR, 0.0) for k in range(1, WINDOW + 1)) / WINDOW


def _liquidation_day(path: Path, parse: Callable[[Any], list[Any]]) -> dict[str, Any]:
    """One day file of one venue: the symbol's events, the connected stretches and where each session began and ended."""
    records = sorted(liq_store.read_records(path), key=lambda r: (int(r["receive_ns"]), int(r.get("mono_ns", 0))))
    events: list[list[Any]] = []
    sessions: dict[str, list[Any]] = {}  # id -> [first proof, last proof, closed]
    for record in records:
        sid, ns = record.get("session_id"), int(record["receive_ns"])
        if isinstance(sid, str) and record["kind"] != "connect_failed":
            state = sessions.setdefault(sid, [ns, ns, False])
            if not state[2]:
                state[1], state[2] = ns, record["kind"] == "disconnect"
        if record["kind"] != "message":
            continue
        try:
            found = parse(json.loads(record["payload"]))
        except (liq_events.EventFormatError, KeyError, ValueError):
            continue
        events += [[ns, list(e.key), e.time_ms, e.side, float(e.notional), e.counts] for e in found if e.symbol == SYMBOL]
    joined: list[list[int]] = []
    for part in sorted(liq_store.connected_intervals(records), key=lambda i: i.start_ns):
        if joined and part.start_ns <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], part.end_ns)
        else:
            joined.append([part.start_ns, part.end_ns])
    return {"events": events, "connected": joined, "sessions": sessions}


def read_liquidations(root: Path, end: int, now: datetime, cache: Path | None = None) -> Liquidations:
    first = end - (HISTORY + WINDOW) * HOUR
    ns = liq_store.NS_PER_S
    now_ns = int(now.timestamp() * ns)
    long: Hourly = {}
    short: Hourly = {}
    connected: Hourly = {}
    hours = range(first, end, HOUR)
    for venue, parse in liq_events.PARSERS.items():
        stretches: list[liq_store.Interval] = []
        last: dict[str, tuple[int, bool]] = {}
        seen: set[tuple[Any, ...]] = set()
        for day in _days(first - 86_400, int(now.timestamp())):  # up to now: late arrivals
            path = liq_store.raw_path(root, venue, datetime.fromisoformat(day).date())
            if not path.exists():
                continue
            found = zwischenspeicher.cached(cache, f"liq-{venue}", path, lambda p, parse=parse: _liquidation_day(p, parse), RULES)
            stretches += [liq_store.Interval(lo, min(hi, now_ns)) for lo, hi in found["connected"] if lo < now_ns]
            for sid, (begin, stop, closed) in found["sessions"].items():
                before = last.get(sid)  # a session that runs over midnight is connected across the two files
                if before and not before[1] and 0 < begin - before[0] <= liq_store.MAX_PROOF_GAP_NS and begin < now_ns:
                    stretches.append(liq_store.Interval(before[0], begin))
                last[sid] = (stop, closed)
            for received, key, time_ms, position, usd, counts in found["events"]:
                if not first * ns <= received < now_ns or tuple(key) in seen:
                    continue
                seen.add(tuple(key))
                hour = time_ms // 1000 // HOUR * HOUR
                if counts and first <= hour < end:
                    side = long if position == liq_events.LONG else short
                    side[hour] = side.get(hour, 0.0) + usd
        lost = liq_store.gaps(stretches, first * ns, end * ns)
        open_share = dict.fromkeys(hours, 1.0)
        for lo, hi in lost:
            for hour in range(int(lo // ns // HOUR * HOUR), math.ceil(hi / ns), HOUR):
                if hour in open_share:
                    open_share[hour] -= (min(hi, (hour + HOUR) * ns) - max(lo, hour * ns)) / (HOUR * ns)
        for hour, share in open_share.items():
            connected[hour] = min(connected.get(hour, 1.0), share)
    for hour in hours:
        long.setdefault(hour, 0.0)
        short.setdefault(hour, 0.0)
    return Liquidations(long, short, connected)


def read_premium(root: Path, now: datetime) -> tuple[float, float]:
    """Coinbase price against Bybit's index price: both answers fresh and from the same moment, or nothing."""
    now_ms = now.timestamp() * 1000
    latest: dict[str, tuple[float, float]] = {}
    day_ms = 86_400_000
    for row in quellen.read_day(root, int(now_ms) - day_ms) + quellen.read_day(root, int(now_ms)):
        recv, name = row.get("recv_ms"), row.get("source")
        if not row.get("ok") or not isinstance(recv, int) or recv > now_ms or name not in ("coinbase_ticker", "bybit_ticker"):
            continue
        data = row.get("data")
        price = lage._bybit(data).get("index") if name == "bybit_ticker" else lage._num(data.get("price") if isinstance(data, dict) else None, True)
        if price:
            latest[name] = (recv, price)
    if len(latest) < 2 or now_ms - min(t for t, _ in latest.values()) > PAIR_S * 1000:
        raise Missing("Kontext-Aufnahme steht")
    (a, coinbase), (b, index) = latest["coinbase_ticker"], latest["bybit_ticker"]
    return min(a, b) / 1000, 100 * (coinbase / index - 1)


class _Book(wall_rules.Tail):
    """The wall reader, blind to rows received after ``until_ms`` (the file grows while it is read)."""

    until_ms = 0
    since_ms: int | None = None  # start of the unbroken observation the standing walls rest on
    _seen_ms: int | None = None

    def __init__(self, root: Path, symbol: str, skip_before_ms: int) -> None:
        super().__init__(root, symbol, skip_before_ms)
        self.points: list[dict[str, Any]] = []  # where a later run can go on reading

    def _open(self, path: Path, replaced: bool = False) -> None:
        super()._open(path, replaced)
        self._inflate = zwischenspeicher.Inflate(self._note)

    def resume(self, point: Mapping[str, Any]) -> None:
        """Go on inside the opened file; the rows before the point are all older than the window."""
        window = zwischenspeicher.unpack(point["window"])
        self.offset, self._rest = point["offset"], window[window.rfind(b"\n") + 1:]
        self._inflate = zwischenspeicher.Inflate(self._note, window)

    def _feed(self, data: bytes) -> None:
        if isinstance(self._inflate, zwischenspeicher.Inflate):
            self._inflate.offset = self.offset - len(data)
        super()._feed(data)

    def _note(self, offset: int, window: bytes) -> None:
        if window.rfind(b"\n") < 0 or self.path is None:
            return  # one row longer than the window: its beginning would be lost
        times = [t for t in map(wall_rules._recv_ms, window.split(b"\n")[1:-1]) if t < 1 << 62]
        same = [p for p in self.points if p["file"] == self.path.name]
        if times and (not same or max(times) - same[-1]["recv_ms"] >= POINT_S * 1000):
            self.points.append({"file": self.path.name, "inode": self._inode, "offset": offset, "recv_ms": max(times),
                                "before": _before(self.path, offset), "window": zwischenspeicher.pack(window)})

    def _row(self, row: dict) -> None:
        if row.get("recv_ms", 0) > self.until_ms:
            return
        super()._row(row)
        scan = self.tracker.last_scan_ms
        if scan is None:
            self.since_ms = None
        elif self._seen_ms is None or self.since_ms is None or scan - self._seen_ms > 3 * wall_rules.SCAN_SECONDS * 1000:
            self.since_ms = scan
        self._seen_ms = scan


def _still_there(path: Path, point: Mapping[str, Any]) -> bool:
    """The point lies in this very file and the bytes before it are the ones it was taken from."""
    stat = path.stat()
    if point["file"] != path.name or point["inode"] != stat.st_ino or point["offset"] > stat.st_size:
        return False
    return _before(path, point["offset"]) == point["before"]


def _before(path: Path, offset: int) -> str:
    with path.open("rb") as handle:
        handle.seek(max(0, offset - CHECK_BYTES))
        return handle.read(min(offset, CHECK_BYTES)).hex()


def _follow(tail: _Book, now_ms: int, start: Path, points: Iterable[Mapping[str, Any]]) -> _Book:
    tail.until_ms = now_ms
    tail._open(start)
    usable = [p for p in points if p["recv_ms"] < (tail.skip_before_ms or 0) - MARGIN_MS and _still_there(start, p)]
    if usable:
        tail.resume(max(usable, key=lambda p: p["offset"]))
    tail.advance(1 << 40)
    return tail


def read_book(root: Path, now: datetime, cache: Path | None = None) -> dict[str, Any]:
    """Standing walls and resting quantity within 1 % of the mid price, read with the unchanged wall rules."""
    now_ms = int(now.timestamp() * 1000)
    skip = now_ms - wall_rules.LOOKBACK_SECONDS * 1000
    files = wall_rules.segments(root, SYMBOL)
    if not files:
        raise Missing("keine Orderbuch-Aufnahme")
    # start in the file of the day the window begins: just after midnight the book comes from yesterday's file
    first_day = datetime.fromtimestamp(skip / 1000, timezone.utc).date().isoformat()
    start = next((f for f in reversed(files) if f.name[:10] <= first_day), files[0])
    place = cache / "orderbuch.json" if cache else None
    kept = zwischenspeicher.read_json(place) if place else None
    points = kept["points"] if isinstance(kept, dict) and kept.get("format") == zwischenspeicher.FORMAT else []
    tail = _Book(root, SYMBOL, skip)
    try:
        _follow(tail, now_ms, start, points)
        if tail.error and points:
            points, tail = [], _Book(root, SYMBOL, skip)
            _follow(tail, now_ms, start, points)  # never let a bad point cost the book
    finally:  # also when the limit is reached: the next run goes on from here instead of starting over
        if place:
            every = [*points, *tail.points]
            recent = [p for p in every if p["recv_ms"] >= skip - 2 * POINT_S * 1000]
            zwischenspeicher.write_json(place, {"format": zwischenspeicher.FORMAT, "points": recent or every[-1:]})
    view = tail.view()
    if not view["synced"] or view["mid"] is None or view["last_event_ms"] is None:
        raise Missing("Orderbuch ohne gültigen Stand")
    as_of = view["last_event_ms"] / 1000
    if now.timestamp() - as_of > 300:
        raise Missing("Orderbuch-Aufnahme steht")
    mid = view["mid"]
    bids = math.fsum(float(p) * float(q) for p, q in tail.book.bids.items() if float(p) >= mid * (1 - DEPTH_PCT))
    asks = math.fsum(float(p) * float(q) for p, q in tail.book.asks.items() if float(p) <= mid * (1 + DEPTH_PCT))
    judged = dict(zip(("bid", "ask"), (len(side) >= wall_rules.MIN_BUCKETS for side in wall_rules.buckets(tail.book, tail.tracker.width)[:2]), strict=True))
    return {"as_of": as_of, "mid": mid, "bids": bids, "asks": asks, "walls": view["walls_all"], "judged": judged,
            "observed_s": as_of - (tail.since_ms or view["last_event_ms"]) / 1000}


# --- the row ---------------------------------------------------------------------------------


def _at(points: Mapping[int, float], moment: int, max_age: int) -> tuple[int, float] | None:
    """Latest point at or before ``moment``, not older than ``max_age`` seconds (hourly or minute grid)."""
    for t in range(moment, moment - max_age - 1, -60):
        if t in points:
            return t, points[t]
    return None


class _Row:
    """Collects numbers per question. A failing input becomes a missing number and never stops the others."""

    def __init__(self) -> None:
        self.questions: dict[str, dict[str, Any]] = {q: {} for q in QUESTIONS}

    def add(self, question: str, key: str, name: str, build: Callable[[], dict[str, Any]]) -> None:
        try:
            result = build()
        except TimeUp:
            result = missing(name, TIME_UP)
        except Exception as error:  # noqa: BLE001 - one broken input must not cost the whole row
            result = missing(name, str(error) if isinstance(error, Missing) else f"{type(error).__name__}: {error}")
        self.questions[question][key] = result


def _lazy(read: Callable[[], Any], deadline: float = math.inf) -> Callable[[], Any]:
    """Read once; a failure is kept and raised again for every number that needs the input. Nothing is begun after the deadline."""
    kept: list[tuple[bool, Any]] = []

    def get() -> Any:
        if not kept:
            try:
                if time.monotonic() >= deadline:
                    raise TimeUp
                kept.append((True, read()))
            except TimeUp:
                kept.append((False, Missing(TIME_UP)))
            except Exception as error:  # noqa: BLE001 - reported per number
                kept.append((False, error))
        ok, result = kept[0]
        if not ok:
            raise result
        return result

    return get


def build(src: Sources, now: datetime, fetch: Fetch = fetch_json, deadline: float = math.inf) -> dict[str, Any]:
    end = int(now.timestamp()) // HOUR * HOUR
    row = _Row()
    data = src.tim_data.expanduser()
    spot = _lazy(lambda: read_spot(fetch, end), deadline)
    perp = _lazy(lambda: read_perp(data / "perp_flow", end, src.cache), deadline)
    options = _lazy(lambda: read_options(src.options_dirs, end, now, src.cache), deadline)
    dvol = _lazy(lambda: read_dvol(src.options_dirs, end, now, src.cache), deadline)
    liquidations = _lazy(lambda: read_liquidations(liq_store.data_root(src.liquidations), end, now, src.cache), deadline)
    book = _lazy(lambda: read_book(src.book_root.expanduser(), now, src.cache), deadline)
    own = _lazy(lambda: _own_history(src.root, end), deadline)
    gamma = _lazy(lambda: _gamma_rows(data / "options" / "gamma_levels.jsonl", now), deadline)

    def window(name: str, value_at: Callable[[int], float | None], reason: str, unit: str = "USD", digits: int = 0,
               **extra: Any) -> dict[str, Any]:
        value = value_at(end)
        if value is None:
            raise Missing(reason)
        return number(name, value, unit, end, now, history_of(value_at, end), digits=digits, **extra)

    # 1 how much does it move
    row.add("bewegung", "schwankung_24h", "Schwankung 24 h", lambda: window(
        "Schwankung 24 h", spot().volatility, "Spot-Kerzen unvollständig", "%", 2))
    row.add("bewegung", "spanne_24h", "Spanne 24 h", lambda: window(
        "Spanne 24 h", spot().range_pct, "Spot-Kerzen unvollständig", "%", 2))

    def dvol_now() -> dict[str, Any]:
        minutes = dvol()
        current = _at(minutes, int(now.timestamp()) // 60 * 60, MAX_AGE_S)
        if current is None:
            raise Missing("DVOL-Aufnahme steht")

        def at(moment: int) -> float | None:
            point = _at(minutes, moment - 60, HOUR)
            return None if point is None else point[1]

        return number("Erwartete Schwankung (DVOL)", current[1], "% im Jahr", current[0] + 60, now, history_of(at, end))

    row.add("bewegung", "dvol", "Erwartete Schwankung (DVOL)", dvol_now)

    # 2 how much is traded
    row.add("umsatz", "spot_24h", "Umsatz Spot 24 h", lambda: window(
        "Umsatz Spot 24 h", lambda e: rolling(spot().volume, e), "Spot-Kerzen unvollständig"))
    row.add("umsatz", "perp_24h", "Umsatz Perp 24 h", lambda: window(
        "Umsatz Perp 24 h", lambda e: rolling(perp().volume, e, perp().known), "Perp-Aufnahme mit Lücke"))
    row.add("umsatz", "optionen_24h", "Umsatz Optionen 24 h (Prämien)", lambda: window(
        "Umsatz Optionen 24 h (Prämien)", lambda e: rolling(options().premium, e, options().known), "Options-Aufnahme mit Lücke",
        abdeckung=round(options().coverage(end), 4)))

    # 3 who is pressing
    row.add("druck", "spot_delta_24h", "Käufer minus Verkäufer Spot 24 h", lambda: window(
        "Käufer minus Verkäufer Spot 24 h", lambda e: rolling(spot().delta, e), "Spot-Kerzen unvollständig"))
    row.add("druck", "perp_delta_24h", "Käufer minus Verkäufer Perp 24 h", lambda: window(
        "Käufer minus Verkäufer Perp 24 h", lambda e: rolling(perp().delta, e, perp().known), "Perp-Aufnahme mit Lücke"))
    row.add("druck", "optionen_delta_24h", "Optionen: Wetten auf hoch minus runter 24 h", lambda: window(
        "Optionen: Wetten auf hoch minus runter 24 h", lambda e: rolling(options().delta, e, options().known),
        "Options-Aufnahme mit Lücke", abdeckung=round(options().coverage(end), 4)))

    prices = _lazy(lambda: read_premium(src.root, now), deadline)

    def premium() -> dict[str, Any]:
        t, value = prices()
        return number("Aufschlag Coinbase", value, "%", t, now, own().get("coinbase_aufschlag", []), digits=3)

    row.add("druck", "coinbase_aufschlag", "Aufschlag Coinbase", premium)

    # 4 who is positioned
    def interest(read: Callable[[], dict[int, float]], name: str, change: bool) -> dict[str, Any]:
        levels = {t: v for t, v in read().items() if t <= end}

        def change_at(moment: int) -> float | None:
            a, b = levels.get(moment), levels.get(moment - WINDOW * HOUR)
            return None if a is None or not b else 100 * (a / b - 1)

        value_at = change_at if change else levels.get
        current = next((t for t in (end, end - HOUR) if value_at(t) is not None), None)
        if current is None:
            raise Missing("Open Interest nicht aktuell")
        return number(name, value_at(current), "%" if change else "BTC", current, now, history_of(value_at, current))

    for venue, file in (("binance", "oi-BTCUSDT-1h.jsonl"), ("bybit", "oi-BTCUSDT-bybit-1h.jsonl")):
        label = f"Offene Positionen {venue.capitalize()}"
        held = _lazy(lambda file=file: points(read_jsonl(data / "perp_flow" / file), lambda r: (r["t"], r["oi"])), deadline)
        row.add("positionen", f"oi_{venue}", label, lambda held=held, label=label: interest(held, label, False))
        row.add("positionen", f"oi_{venue}_24h", f"{label}, Änderung 24 h",
                lambda held=held, label=label: interest(held, f"{label}, Änderung 24 h", True))

    settled = _lazy(lambda: fetch(FUNDING_URL.format(end=int(now.timestamp() * 1000))), deadline)

    def funding() -> dict[str, Any]:
        rates = sorted((int(r["fundingTime"]) // 1000, 100 * float(r["fundingRate"]))
                       for r in settled())
        rates = [r for r in rates if r[0] <= now.timestamp()]
        if not rates or now.timestamp() - rates[-1][0] > 9 * HOUR:
            raise Missing("Funding nicht aktuell")
        t, value = rates[-1]
        past = [v for when, v in rates[:-1] if when > t - 30 * 86_400 - HOUR]
        return number("Funding (letzte Abrechnung)", value, "% je 8 h", t, now, past, expected=90, digits=4)

    row.add("positionen", "funding", "Funding (letzte Abrechnung)", funding)
    for key, side, name in (("liq_long_24h", "long", "Liquidierte Longs 24 h"), ("liq_short_24h", "short", "Liquidierte Shorts 24 h")):
        row.add("positionen", key, name, lambda side=side, name=name: window(
            name, lambda e: rolling(getattr(liquidations(), side), e, liquidations().known), "Liquidations-Aufnahme mit Lücke",
            abdeckung=round(liquidations().coverage(end), 4), hinweis="Untergrenze: die Börsen melden nicht jede Liquidation"))

    # 5 where are obstacles
    def depth(key: str, name: str) -> dict[str, Any]:
        state = book()
        if state["observed_s"] < OBSERVED_S:
            raise Missing("Orderbuch erst seit weniger als 60 min ohne Unterbrechung beobachtet")
        value = state["bids"] - state["asks"] if key == "tiefe_ueberhang" else state[{"tiefe_kauf": "bids", "tiefe_verkauf": "asks"}[key]]
        return number(name, value, "USD", state["as_of"], now, own().get(key, []), digits=0,
                      hinweis="Untergrenze: weit entfernte Orders, die sich lange nicht ändern, fehlen")

    for key, name in (("tiefe_kauf", "Kauforders bis 1 % unter dem Preis"), ("tiefe_verkauf", "Verkaufsorders bis 1 % über dem Preis"),
                      ("tiefe_ueberhang", "Überhang Kauf- minus Verkaufsorders")):
        row.add("hindernisse", key, name, lambda key=key, name=name: depth(key, name))

    def wall(side: str, name: str) -> dict[str, Any]:
        state = book()
        if state["observed_s"] < wall_rules.STAND_SECONDS or not state["judged"][side]:
            raise Missing("Orderbuch zu kurz beobachtet, um Mauern zu beurteilen")
        walls = [w for w in state["walls"] if w["side"] == side]
        if not walls:
            return {**number(name, 0, "USD", state["as_of"], now), "wert": None, "keine": "keine Mauer, die 30 min steht"}
        near = min(walls, key=lambda w: abs((w["low"] + w["high"]) / 2 - state["mid"]))
        middle = (near["low"] + near["high"]) / 2
        return number(name, near["notional_usd"], "USD", state["as_of"], now, digits=0, von=near["low"], bis=near["high"],
                      abstand_pct=round(100 * (middle / state["mid"] - 1), 2), anzahl=len(walls))

    row.add("hindernisse", "mauer_unten", "Nächste Kaufmauer", lambda: wall("bid", "Nächste Kaufmauer"))
    row.add("hindernisse", "mauer_oben", "Nächste Verkaufsmauer", lambda: wall("ask", "Nächste Verkaufsmauer"))

    def gamma_now() -> dict[str, Any]:
        rows = gamma()
        t, last = rows[-1]
        if now.timestamp() - t > MAX_AGE_S:
            raise Missing("Gamma-Stand zu alt")
        if not isinstance(last.get("net_gex_usd_per_1pct"), (int, float)):
            raise Missing("Gamma-Stand unvollständig")
        hourly: dict[int, float] = {}
        for when, item in rows:  # last state known at each full hour
            if isinstance(item.get("net_gex_usd_per_1pct"), (int, float)):
                hourly[int(math.ceil(when / HOUR) * HOUR)] = float(item["net_gex_usd_per_1pct"])
        return number("Gamma der Optionshändler", float(last["net_gex_usd_per_1pct"]), "USD je 1 %", t, now,
                      history_of(hourly.get, end), digits=0, zone_oben=last.get("call_wall"), zone_unten=last.get("put_wall"),
                      kippmarke=last.get("gamma_flip"), regime=last.get("regime"))

    row.add("hindernisse", "gamma", "Gamma der Optionshändler", gamma_now)

    def profile() -> dict[str, Any]:
        if not perp().known(end):
            raise Missing("Perp-Aufnahme mit Lücke")
        found = profile_from_rows(perp().window_rows, perp().tick)
        if found is None:
            raise Missing("keine Perp-Trades")
        return number("Meistgehandelter Preis 24 h", found["poc_mid"], "USD", end, now, digits=1, oben=found["vah"], unten=found["val"])

    row.add("hindernisse", "volumen_profil", "Meistgehandelter Preis 24 h", profile)

    try:
        price = spot().close[end - HOUR]
    except Exception:  # noqa: BLE001 - the spot numbers already name the reason
        price = None
    gaps = [f"{q}.{k}: {n['fehlt']}" for q, numbers in row.questions.items() for k, n in numbers.items() if "fehlt" in n]
    return {"version": VERSION, "symbol": SYMBOL, "stunde": datetime.fromtimestamp(end, timezone.utc).isoformat(),
            "gerechnet": now.isoformat(), "preis": price, "fragen": row.questions, "fehlt": gaps}


def _own_history(root: Path, end: int) -> dict[str, list[float]]:
    """Order book depth and Coinbase premium of earlier rows: their raw files are too large to replay every hour."""
    hours: dict[str, dict[str, float]] = {}
    first = end - HISTORY * HOUR
    for day in _days(first, end):
        for row in read_jsonl(root / "basis" / f"{day}.jsonl"):
            try:
                hour, numbers = row["stunde"], {**row["fragen"]["hindernisse"], **row["fragen"]["druck"]}
                if not first <= datetime.fromisoformat(hour).timestamp() < end:
                    continue
                for key in OWN:
                    if numbers.get(key, {}).get("wert") is not None:
                        hours.setdefault(key, {})[hour] = float(numbers[key]["wert"])
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # not a row of this file's shape
    return {key: list(values.values()) for key, values in hours.items()}


def _gamma_rows(path: Path, now: datetime) -> list[tuple[float, dict[str, Any]]]:
    rows = []
    for row in read_jsonl(path):
        try:
            rows.append((datetime.fromisoformat(row["as_of"]).timestamp(), row))
        except (KeyError, TypeError, ValueError):
            continue
    rows = sorted((r for r in rows if r[0] <= now.timestamp() and r[1].get("symbol", SYMBOL) == SYMBOL), key=lambda r: r[0])
    if not rows:
        raise Missing("kein Gamma-Stand")
    same = rows[-1][1].get("schema")
    return [r for r in rows if r[1].get("schema") == same]  # an older schema counted differently


def _skipped(root: Path, end: int) -> list[dict[str, Any]]:
    """A row for every hour since the last one that no run has answered for (Mac off, run killed): missing, not silent."""
    hours = []
    for path in sorted((root / "basis").glob("????-??-??.jsonl"))[-2:]:
        for row in read_jsonl(path):
            try:
                hours.append(int(datetime.fromisoformat(row["stunde"]).timestamp()))
            except (KeyError, TypeError, ValueError):
                continue
    if not hours:
        return []
    return [{"version": VERSION, "symbol": SYMBOL, "stunde": datetime.fromtimestamp(hour, timezone.utc).isoformat(),
             "ausgelassen": True, "fehlt": ["alles: kein Lauf in dieser Stunde"]} for hour in range(max(max(hours) + HOUR, end - SKIPPED_DAYS * 86_400), end, HOUR)]


def _append(root: Path, row: Mapping[str, Any]) -> Path:
    out = root / "basis" / f"{row['stunde'][:10]}.jsonl"
    torn = out.exists() and out.stat().st_size > 0 and out.read_bytes()[-1:] != b"\n"  # a crash cut the last line off
    with out.open("a", encoding="utf-8") as handle:
        if torn:
            handle.write("\n")
        handle.write(json.dumps(row, separators=(",", ":"), sort_keys=True, ensure_ascii=False) + "\n")
    return out


def run_once(src: Sources, now: datetime | None = None, fetch: Fetch = fetch_json, limit: float | None = None) -> Path | None:
    """Compute and append the row of this hour; ``None`` if another run is still at it."""
    (src.root / "basis").mkdir(parents=True, exist_ok=True)
    with (src.root / "basis" / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        now = now or datetime.now(timezone.utc)
        if limit is None:
            row = build(src, now, fetch)
        else:
            row = _limited(src, now, fetch, limit)
        for hour in _skipped(src.root, int(now.timestamp()) // HOUR * HOUR):
            _append(src.root, hour)
        return _append(src.root, row)


def _limited(src: Sources, now: datetime, fetch: Fetch, limit: float) -> dict[str, Any]:
    def stop(*_: Any) -> None:
        raise TimeUp

    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, limit, REPEAT_S)
    try:
        return build(src, now, fetch, time.monotonic() + limit)
    except TimeUp:  # hit between two numbers: name everything as missing rather than lose the row
        signal.setitimer(signal.ITIMER_REAL, 0)
        return build(src, now, fetch, -math.inf)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
