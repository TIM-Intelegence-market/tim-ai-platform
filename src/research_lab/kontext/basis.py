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

    python -m src.research_lab.kontext basis --root ~/Documents/TIM/marktdaten/kontext --tim-data ~/TIM-live/data
"""
from __future__ import annotations

import gzip
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from src.dashboard.footprint_data import profile_from_rows
from src.research_lab.bitunix.recorder import read_segment
from src.research_lab.kontext import lage, quellen
from src.research_lab.liquidations import events as liq_events
from src.research_lab.liquidations import store as liq_store
from src.research_lab.options_flow import contract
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

Fetch = Callable[[str], Any]
Hourly = dict[int, float]  # start of the hour (epoch seconds) -> value of that hour


class Missing(ValueError):
    """An input is not there or not proven complete; the text is the reason shown."""


@dataclass(frozen=True)
class Sources:
    """Where the inputs lie. ``root`` is the context recorder's folder, the row is written below it."""

    root: Path
    tim_data: Path
    options_dirs: tuple[Path, ...] = OPTIONS_DIRS
    book_root: Path = BOOK_ROOT
    liquidations: Path | None = None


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


def read_perp(folder: Path, end: int) -> Perp:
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
        for bucket, level, sold, bought in json.loads(gzip.decompress(path.read_bytes()))["rows"]:
            if not first <= bucket < end:
                continue
            hour, price = int(bucket // HOUR * HOUR), level + tick / 2
            volume[hour] = volume.get(hour, 0.0) + (sold + bought) * price
            delta[hour] = delta.get(hour, 0.0) + (bought - sold) * price
            if bucket >= end - WINDOW * HOUR:
                window.append([bucket, level, sold, bought])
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


def read_options(dirs: Sequence[Path], end: int, now: datetime) -> Options:
    """Premium per hour. Blocks and liquidations count as turnover but not as pressure: they are no opinion of a taker."""
    first, now_ms = end - (HISTORY + WINDOW) * HOUR, now.timestamp() * 1000
    premium: Hourly = {}
    delta: Hourly = {}
    gaps: list[tuple[float, float]] = []
    seen: set[str] = set()
    times: list[float] = []
    for path in _option_segments(dirs, "TRADES", first):
        for row in read_segment(path)[0]:
            if row.get("kind") == "gap" and row.get("from_ms") and row.get("to_ms"):
                gaps.append((row["from_ms"] / 1000, row["to_ms"] / 1000))
            if row.get("kind") != "trade" or row.get("recv_ms", math.inf) > now_ms:
                continue
            try:
                trade = contract.normalize_trade(row["raw"], int(row["recv_ms"]))
            except (contract.Rejected, KeyError, TypeError, ValueError):
                continue
            if trade["trade_id"] in seen:
                continue
            seen.add(trade["trade_id"])
            t = trade["ts_ms"] / 1000
            times.append(t)
            if not first <= t < end:
                continue
            hour = int(t // HOUR * HOUR)
            premium[hour] = premium.get(hour, 0.0) + trade["premium_usd"]
            if not (trade["block"] or trade["liquidation"]):
                delta[hour] = delta.get(hour, 0.0) + direction(trade) * trade["premium_usd"]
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


def read_dvol(dirs: Sequence[Path], end: int, now: datetime) -> dict[int, float]:
    """Start of each closed one-minute DVOL candle (epoch seconds) -> close."""
    first, now_ms = end - HISTORY * HOUR, now.timestamp() * 1000
    out: dict[int, float] = {}
    for path in _option_segments(dirs, "DVOL", first):
        for row in read_segment(path)[0]:
            recv = row.get("recv_ms", math.inf)
            if row.get("kind") != "dvol" or recv > now_ms:
                continue
            candles = points((row.get("result") or {}).get("data") or [], lambda c: (c[0] // 1000, c[4]))
            out.update((t, v) for t, v in candles.items() if (t + 60) * 1000 <= recv)  # the running candle may still change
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


def read_liquidations(root: Path, end: int, now: datetime) -> Liquidations:
    first = end - (HISTORY + WINDOW) * HOUR
    ns = liq_store.NS_PER_S
    long: Hourly = {}
    short: Hourly = {}
    connected: Hourly = {}
    hours = range(first, end, HOUR)
    for venue, parse in liq_events.PARSERS.items():
        records = liq_store.records_between(root, venue, first * ns, int(now.timestamp() * ns))  # up to now: late arrivals
        found = []
        for record in records:
            if record["kind"] != "message":
                continue
            try:
                found += parse(json.loads(record["payload"]))
            except (liq_events.EventFormatError, KeyError, ValueError):
                continue
        for event in liq_events.dedupe(found):
            hour = event.time_ms // 1000 // HOUR * HOUR
            if event.symbol != SYMBOL or not event.counts or not first <= hour < end:
                continue
            side = long if event.side == liq_events.LONG else short
            side[hour] = side.get(hour, 0.0) + float(event.notional)
        lost = liq_store.gaps(liq_store.connected_intervals(records), first * ns, end * ns)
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


def read_book(root: Path, now: datetime) -> dict[str, Any]:
    """Standing walls and resting quantity within 1 % of the mid price, read with the unchanged wall rules."""
    now_ms = int(now.timestamp() * 1000)
    skip = now_ms - wall_rules.LOOKBACK_SECONDS * 1000
    files = wall_rules.segments(root, SYMBOL)
    if not files:
        raise Missing("keine Orderbuch-Aufnahme")
    tail = _Book(root, SYMBOL, skip)
    tail.until_ms = now_ms
    # start in the file of the day the window begins: just after midnight the book comes from yesterday's file
    first_day = datetime.fromtimestamp(skip / 1000, timezone.utc).date().isoformat()
    tail._open(next((f for f in reversed(files) if f.name[:10] <= first_day), files[0]))
    tail.advance(1 << 40)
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
        except Exception as error:  # noqa: BLE001 - one broken input must not cost the whole row
            result = missing(name, str(error) if isinstance(error, Missing) else f"{type(error).__name__}: {error}")
        self.questions[question][key] = result


def _lazy(read: Callable[[], Any]) -> Callable[[], Any]:
    """Read once; a failure is kept and raised again for every number that needs the input."""
    kept: list[tuple[bool, Any]] = []

    def get() -> Any:
        if not kept:
            try:
                kept.append((True, read()))
            except Exception as error:  # noqa: BLE001 - reported per number
                kept.append((False, error))
        ok, result = kept[0]
        if not ok:
            raise result
        return result

    return get


def build(src: Sources, now: datetime, fetch: Fetch = fetch_json) -> dict[str, Any]:
    end = int(now.timestamp()) // HOUR * HOUR
    row = _Row()
    data = src.tim_data.expanduser()
    spot = _lazy(lambda: read_spot(fetch, end))
    perp = _lazy(lambda: read_perp(data / "perp_flow", end))
    options = _lazy(lambda: read_options(src.options_dirs, end, now))
    dvol = _lazy(lambda: read_dvol(src.options_dirs, end, now))
    liquidations = _lazy(lambda: read_liquidations(liq_store.data_root(src.liquidations), end, now))
    book = _lazy(lambda: read_book(src.book_root.expanduser(), now))
    own = _lazy(lambda: _own_history(src.root, end))
    gamma = _lazy(lambda: _gamma_rows(data / "options" / "gamma_levels.jsonl", now))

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

    def premium() -> dict[str, Any]:
        t, value = read_premium(src.root, now)
        return number("Aufschlag Coinbase", value, "%", t, now, own().get("coinbase_aufschlag", []), digits=3)

    row.add("druck", "coinbase_aufschlag", "Aufschlag Coinbase", premium)

    # 4 who is positioned
    def interest(file: str, name: str, change: bool) -> dict[str, Any]:
        levels = {t: v for t, v in points(read_jsonl(data / "perp_flow" / file), lambda r: (r["t"], r["oi"])).items() if t <= end}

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
        row.add("positionen", f"oi_{venue}", label, lambda file=file, label=label: interest(file, label, False))
        row.add("positionen", f"oi_{venue}_24h", f"{label}, Änderung 24 h",
                lambda file=file, label=label: interest(file, f"{label}, Änderung 24 h", True))

    def funding() -> dict[str, Any]:
        rates = sorted((int(r["fundingTime"]) // 1000, 100 * float(r["fundingRate"]))
                       for r in fetch(FUNDING_URL.format(end=int(now.timestamp() * 1000))))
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


def run_once(src: Sources, now: datetime | None = None, fetch: Fetch = fetch_json) -> Path:
    now = now or datetime.now(timezone.utc)
    row = build(src, now, fetch)
    out = src.root / "basis" / f"{row['stunde'][:10]}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    torn = out.exists() and out.stat().st_size > 0 and out.read_bytes()[-1:] != b"\n"  # a crash cut the last line off
    with out.open("a", encoding="utf-8") as handle:
        if torn:
            handle.write("\n")
        handle.write(json.dumps(row, separators=(",", ":"), sort_keys=True, ensure_ascii=False) + "\n")
    return out
