"""The Rust orderflow core (tools/rust/engine) must give exactly the values of the Python reference.

References: ``CandleAggregator`` for candles, ``LiveOrderflowTracker`` for windows, visibility and late trades, and exact
integer sums (``to_units``) for footprint and CVD. Skipped where the binary is not built (``cargo build --release`` in
tools/rust/engine).
"""
from __future__ import annotations

import json
import os
import random
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.data_ingestion.aggregator import TIMEFRAME_SECONDS, CandleAggregator
from src.models.market_data import Trade
from src.orderflow.live_state import LiveOrderflowTracker
from src.research_lab.depth.book import ASK, BID, to_units
from src.research_lab.depth.sync import DepthSync
from tools.rust.engine.lage import RustLage

BINARY = Path(__file__).resolve().parents[1] / "tools" / "rust" / "engine" / "target" / "release" / "tim-engine"
# TIM_ENGINE_REQUIRED=1 turns a missing build into failures instead of skips.
pytestmark = pytest.mark.skipif(not BINARY.exists() and not os.environ.get("TIM_ENGINE_REQUIRED"), reason="Rust engine not built")

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
START = 1_714_607_100_000  # 01.05.2024 23:45 UTC: every stream crosses a UTC day
TIMEFRAMES = ("1m", "5m", "15m", "1h")
LEVEL = 5


def _time(ms: int) -> datetime:
    return EPOCH + timedelta(milliseconds=ms)


def _line(trade: tuple, available: int) -> str:
    trade_id, ms, price, qty, maker = trade
    return f"T {available} " + json.dumps({"e": "aggTrade", "a": trade_id, "p": price, "q": qty, "T": ms, "m": maker})


def _run(lines: list[str], level: str = str(LEVEL)) -> subprocess.CompletedProcess:
    return subprocess.run([str(BINARY), level], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=60)


def _rows(lines: list[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """Candles, holes, snapshots."""
    done = _run(lines)
    assert done.returncode == 0, done.stderr
    rows = [json.loads(line) for line in done.stdout.splitlines()]
    return tuple([r for r in rows if key in r] for key in ("timeframe", "hole", "schema"))


class Market:
    """A random market of two hours and what of it was delivered: gaps, repeats, refills, late and side-less trades."""

    def __init__(self, seed: int, minutes: int = 125) -> None:
        rng = random.Random(seed)
        pace = rng.choice((2_000, 6_000, 15_000))
        ms, price, clock = START, 6_000_000, START
        self.true: dict[int, tuple] = {}  # every trade that happened, by id
        delivered: list[tuple[tuple, int, int]] = []  # trade, its availability, clock of the reader
        missing: list[tuple] = []
        pause = START + rng.randint(20, 80) * 60_000 if seed % 3 == 0 else None
        trade_id = 1000
        while ms < START + minutes * 60_000:
            ms += rng.choice((0, 0, 1, 50, 400, 1000, rng.randint(0, pace), rng.randint(0, pace)))
            if pause and ms > pause:
                ms, pause = ms + rng.randint(29, 34) * 60_000, None
            trade_id += 1
            price += rng.randint(-900, 900)
            qty = rng.choice(("0.00001000", "0.00012", "0.1", "0.20000000", "1", f"{rng.randint(1, 900_000) / 1e5:.5f}"))
            # A trade that never arrives is dated between its neighbours, nothing else could be known about it.
            fate = rng.random()
            lost, late = fate < 0.006, rng.randint(1, 90_000) if 0.006 <= fate < 0.01 else 0
            trade = (trade_id, ms - late, f"{price // 100}.{price % 100:02d}", qty, rng.choice((True, False, True, False, None)))
            self.true[trade_id] = trade
            if lost:
                missing.append(trade)
                continue
            for again in ([trade], [trade, rng.choice(delivered[-20:])[0]] if delivered else [trade])[rng.random() < 0.01]:
                available = max(clock - 200, again[1] + rng.choice((0, 20, 300, 4000)))
                clock = max(clock, available)
                delivered.append((again, available, clock))
            if missing and rng.random() < 0.003 and clock - missing[-1][1] < 600_000:
                delivered.append((missing.pop(), clock, clock))
        # Snapshots one millisecond before, on and after the moment a trade leaves a window, and at random times.
        moments = {rng.randint(START, clock + 60_000) for _ in range(15)} | {clock + 1000}
        for _ in range(8):
            edge = rng.choice(delivered)[0][1] + rng.choice((0, 60, 300, 900, 1380, 1800)) * 1000
            moments |= {edge - 1, edge, edge + 1}
        waiting, self.stream = sorted(moments), []
        shown = 0
        for trade, available, now in delivered:
            while waiting and waiting[0] < now:
                shown = waiting.pop(0)
                self.stream.append(("S", shown))
            # Read after that snapshot, so it was not available at it.
            self.stream.append(("T", (trade, max(available, shown + 1))))
        self.stream += [("S", moment) for moment in waiting]


def _lines(stream: list[tuple]) -> list[str]:
    return [_line(*payload) if kind == "T" else f"S {payload}" for kind, payload in stream]


def _trade(trade: tuple) -> Trade:
    return Trade("BTCUSDT", float(trade[2]), float(trade[3]), _time(trade[1]), trade[0], trade[4])


def _context(moment: int) -> tuple[list[dict], dict, dict | None]:
    """Levels near the price, a perp store and on every other snapshot a running day profile, all made from the time."""
    rng = random.Random(moment)
    start = moment // 300_000 * 300 - 900
    perp = {"symbol": "BTCUSDT", "bucket_seconds": 300, "updated_at": _time(moment - 1000).isoformat(),
            "days": {"x": [[start + 300 * i, 60000, rng.random(), rng.random()] for i in range(3)]}}
    levels = [{"name": f"L{i}", "price": 60000 + rng.randint(-600, 600) + rng.random()} for i in range(5)]
    profile = {"rows": [{"price": 59900.0, "volume": 1}, {"price": 60100.0, "volume": 2}], "step": 5, "delta": 12.34567}
    return levels, perp, profile if moment % 2 else None


def _reference(stream: list[tuple]) -> tuple[list[tuple], list[tuple]]:
    """What the Python tracker itself accepts, and per snapshot (state, minutes, accepted trades it could see)."""
    tracker, kept, states = LiveOrderflowTracker("BTCUSDT", float(LEVEL)), [], []
    for kind, payload in stream:
        if kind == "T":
            if tracker.ingest([_trade(payload[0])], available_at=_time(payload[1])):
                kept.append((payload[0], tracker._last_available * 1000))
        else:
            state = tracker.snapshot(_time(payload), *_context(payload))
            states.append((state, tracker._minutes(payload / 1000, 23), [t for t, seen in kept if seen <= payload + 1e-3]))
    return [t for t, _ in kept], states


SAME = ("trades", "volume", "delta", "buy_share", "unknown_volume", "unknown_trades", "high", "low")


@pytest.mark.parametrize("seed", range(100))
def test_random_markets_match_python(seed: int) -> None:
    market = Market(seed)
    candles, holes, snapshots = _rows(_lines(market.stream))
    kept, states = _reference(market.stream)
    _check_candles(candles, kept)
    used, lage = {t[0] for t in kept}, RustLage("BTCUSDT", LEVEL)
    levels = 0
    moments = [payload for kind, payload in market.stream if kind == "S"]
    assert len(snapshots) == len(states) == len(moments) > 20
    for now, got, (want, minutes, seen) in zip(moments, snapshots, states):
        assert got["price"] == want["price"]
        assert (None if got["last_trade_ms"] is None else _time(got["last_trade_ms"]).isoformat()) == want["last_trade_at"]
        assert got["reader"]["not_yet_visible"] == want["future_trades"]
        assert got["computed_through"] == (seen[-1][0] if seen else None)
        assert (got["status"] in ("VERZUG", "UNBEKANNT")) == (want["last_trade_at"] is None or now - got["last_trade_ms"] > 15_000)
        assert not want["stale"] or got["status"] in ("VERZUG", "UNBEKANNT")  # Python says it after 120 s
        for name, window in want["windows"].items():
            mine = got["windows"][name]
            assert {k: mine[k] for k in SAME} == {k: window[k] for k in SAME}
            assert (mine["known_text"], mine["unknown_text"]) == (window["side_evidence"]["known"], window["side_evidence"]["unknown"])
        assert [(m["volume"], m["delta"]) for m in got["minutes"]] == [(m["volume"], m["delta"]) for m in minutes]
        mine = lage.state(got, *_context(now))
        quality = mine.pop("quality")
        assert quality["status"] == got["status"] and quality["minutes"] == [m["complete"] for m in got["minutes"]]
        assert quality["windows"] == {name: w["complete"] for name, w in got["windows"].items()}
        want = {k: v for k, v in want.items() if k != "quality"}  # Python's own, coarser note on the data
        assert {**mine, "late_dropped": None} == {**want, "late_dropped": None}  # Python skips refills here and counts a repeated late trade twice
        levels += sum(row["tested_15m"] for row in want["levels"])
        today = [t for t in seen if t[1] >= now - now % 86_400_000]
        assert (got["day"] is None) == (not today)
        if got["day"]:
            day = got["day"]
            assert (day["high"], day["low"]) == (max(float(t[2]) for t in today), min(float(t[2]) for t in today))
            assert day["cvd_units"] == sum(to_units(t[3]) * {True: -1, False: 1, None: 0}[t[4]] for t in today)
            assert day["unknown_units"] == sum(to_units(t[3]) for t in today if t[4] is None)
        # Nothing that is known to be missing hides behind "complete": compare with the market as it really was.
        newest = seen[-1][0] if seen else -1
        lost = [t[1] for i, t in market.true.items() if i < newest and i not in used]
        for index, minute in enumerate(got["minutes"]):
            start = now - (23 - index) * 60_000
            assert not (minute["complete"] and any(start <= ms < start + 60_000 for ms in lost))
        for name, seconds in (("1m", 60), ("5m", 300), ("15m", 900)):
            assert not (got["windows"][name]["complete"] and any(now - seconds * 1000 <= ms <= now for ms in lost))
        assert got["status"] != "OK" or not any(now - 23 * 60_000 <= ms <= now for ms in lost)
        assert got["status"] != "OK" or all(m["complete"] for m in got["minutes"])
        if got["day"]:
            assert not (got["day"]["complete"] and any(got["day"]["start_ms"] <= ms <= now for ms in lost))
    assert levels > 20  # there was something to judge
    # A candle says what was known when it closed: no later hole marks it, no earlier one is left out.
    opened = {t: next(c["open_ms"] for c in candles if c["timeframe"] == t) for t in TIMEFRAMES}
    for candle in candles:
        end = candle["open_ms"] + TIMEFRAME_SECONDS[candle["timeframe"]] * 1000
        known = [h["known_ms"] for h in holes if h["from_ms"] < end and h["until_ms"] >= candle["open_ms"]]
        if candle["open_ms"] != opened[candle["timeframe"]]:
            assert not candle["complete"] or not any(ms < candle["known_ms"] for ms in known)
            assert candle["complete"] or any(ms <= candle["known_ms"] for ms in known)
    # A complete candle no hole row reaches into has exactly the trades of the real market.
    for candle in candles:
        width = TIMEFRAME_SECONDS[candle["timeframe"]] * 1000
        inside = [t for t in market.true.values() if candle["open_ms"] <= t[1] < candle["open_ms"] + width and t[0] <= kept[-1][0]]
        if candle["complete"] and not any(h["from_ms"] < candle["open_ms"] + width and h["until_ms"] >= candle["open_ms"] for h in holes):
            assert candle["trade_count"] == len(inside)


def _check_candles(candles: list[dict], kept: list[tuple]) -> None:
    aggregator = CandleAggregator(TIMEFRAMES)
    expected = [c for t in kept for c in aggregator.add_trade(_trade(t))]
    assert len(expected) > 60
    assert [(c["timeframe"], _time(c["open_ms"]), c["open"], c["high"], c["low"], c["close"], c["volume"], c["trade_count"])
            for c in candles] == [(c.timeframe, c.open_time, c.open, c.high, c.low, c.close, c.volume, c.trade_count) for c in expected]
    level = LEVEL * 10**8
    for candle in candles:
        width = TIMEFRAME_SECONDS[candle["timeframe"]] * 1000
        inside = [t for t in kept if candle["open_ms"] <= t[1] < candle["open_ms"] + width]
        assert candle["volume_units"] == sum(to_units(t[3]) for t in inside)
        if candle["timeframe"] == "1m":
            footprint: dict[str, dict[str, int]] = {}
            for t in inside:
                cell = footprint.setdefault(str(to_units(t[2]) // level * level), {"buy": 0, "sell": 0, "unknown": 0})
                cell[{True: "sell", False: "buy", None: "unknown"}[t[4]]] += to_units(t[3])
            assert candle["footprint"] == footprint
        else:
            assert "footprint" not in candle


@pytest.mark.parametrize("seed", range(100, 120))
def test_later_deliveries_never_change_an_earlier_snapshot(seed: int) -> None:
    lines = _lines(Market(seed).stream)
    live = _rows(lines)[2]
    trades, moments = [x for x in lines if x[0] == "T"], [x for x in lines if x[0] == "S"]
    afterwards = _rows(trades + moments)[2]  # the whole future is already read in when the first snapshot is taken
    assert any(x["counts"]["missing_ids"] for x in live) and any(x["counts"]["late"] for x in live)
    for state in live + afterwards:
        state.pop("reader")
        # A long read-in keeps older ids, so it can still tell a repeat where the live run no longer can.
        counts = state["counts"]
        counts["again"] = counts.pop("duplicates") + counts.pop("unchecked")
    assert live == afterwards


def _t(trade_id: int, ms: int, available: int | None = None, qty: str = "1", maker: bool | None = True) -> str:
    return _line((trade_id, ms, "60000", qty, maker), ms if available is None else available)


def _counts(**counts: int) -> dict[str, int]:
    return {"duplicates": 0, "unchecked": 0, "late": 0, "missing_ids": 0} | counts


def test_a_late_trade_does_not_move_the_id_limit() -> None:  # review round 1, F1
    stream = [((10, 1000, "1", "1", False), 1000), ((12, 900, "1", "1", False), 1000), ((11, 1100, "1", "1", False), 1100)]
    tracker = LiveOrderflowTracker("BTCUSDT", float(LEVEL))
    assert [tracker.ingest([_trade(t)], available_at=_time(a)) for t, a in stream] == [1, 0, 1]
    _, holes, (state,) = _rows([*(_line(*x) for x in stream), "S 1100"])
    assert state["windows"]["1m"]["trades"] == tracker.snapshot(_time(1100))["windows"]["1m"]["trades"] == 2
    assert state["computed_through"] == 11 and state["counts"] == _counts(late=1)
    assert [(h["hole"], h["first_id"], h["from_ms"], h["until_ms"]) for h in holes] == [("late", 12, 900, 900)]


def test_a_gap_counts_only_once_it_is_visible() -> None:  # F2
    midnight = START + 15 * 60_000
    steady = [_t(i, midnight - 30 * 60_000 + i * 30_000) for i in range(1, 63)]  # 23:30:30 to 00:01:00
    now = midnight + 60_000
    before, future = f"S {now}", _t(64, now + 5000)
    state = _rows([*steady, before])[2][0]
    assert state["status"] == "OK" and state["day"]["complete"] and all(m["complete"] for m in state["minutes"])
    known = _rows([*steady, future, before, f"S {now + 5000}"])[2]
    assert known[0].pop("reader")["not_yet_visible"] == 1 and state.pop("reader")["not_yet_visible"] == 0
    assert known[0] == state
    assert known[1]["status"] == "LÜCKE" and not known[1]["day"]["complete"] and known[1]["counts"] == _counts(missing_ids=1)


@pytest.mark.parametrize("quiet", [1_799_999, 1_800_000, 1_800_001])
def test_price_after_thirty_quiet_minutes(quiet: int) -> None:  # F3
    tracker = LiveOrderflowTracker("BTCUSDT", float(LEVEL))
    tracker.ingest([_trade((1, START, "60000", "1", True))], available_at=_time(START))
    want = tracker.snapshot(_time(START + quiet))
    _, _, (state,) = _rows([_t(1, START), f"S {START + quiet}"])
    assert state["price"] == want["price"] == (None if quiet > 1_800_000 else 60000)
    assert (state["last_trade_ms"] is None) == (want["last_trade_at"] is None) == (quiet > 1_800_000)
    assert state["status"] == "VERZUG" and state["computed_through"] == 1


def test_a_late_trade_still_on_its_way_is_a_gap() -> None:
    # Id 42 is late and only available at +4 s, id 43 already at +1 s: from then on 42 is known to be missing.
    now = START + 41 * 30_000
    stream = [*(_t(i, START + i * 30_000) for i in range(1, 42)), _t(42, now - 5000, now + 4000), _t(43, now + 1000)]
    _, holes, states = _rows([*stream, *(f"S {now + ms}" for ms in (999, 1000, 3999, 4000))])
    assert [(s["counts"], s["windows"]["5m"]["complete"]) for s in states] == [
        (_counts(), True), (_counts(missing_ids=1), False), (_counts(missing_ids=1), False), (_counts(late=1), False)]
    assert [(h["hole"], h["known_ms"] - now) for h in holes] == [("late", 4000), ("missing", 1000)]


def test_a_first_trade_still_on_its_way_proves_nothing() -> None:  # review round 2, P2
    first = _t(1, START, START + 2_000_000)
    early = f"S {START + 1_500_000}"
    alone, known = _rows([early])[2][0], _rows([first, early])[2][0]
    assert alone.pop("reader")["not_yet_visible"] == 0 and known.pop("reader")["not_yet_visible"] == 1
    assert alone == known and not any(w["complete"] for w in known["windows"].values()) and not any(m["complete"] for m in known["minutes"])


@pytest.mark.parametrize(("available", "complete"), [(70_000, False), (120_000, False), (120_001, True), (500_000, True)])
def test_a_candle_does_not_know_a_later_late_trade(available: int, complete: bool) -> None:  # P3
    # Id 3 is missing since 12:01, but it happened in 12:02. Before it is there, nobody can know that.
    noon = START - 45 * 60_000 - 11 * 3_600_000
    steady = [_t(i, noon + ms) for i, ms in ((1, 0), (2, 60_000), (4, 70_000), (5, 120_000), (6, 150_000))]
    candles, holes, _ = _rows([*steady, _t(3, noon + 140_000, noon + 60_000 + available), _t(7, noon + 180_000)])
    minute = [c for c in candles if c["timeframe"] == "1m"]
    assert [c["complete"] for c in minute] == [False, False, complete]
    assert [(h["hole"], h["known_ms"] - noon) for h in holes] == [("missing", 70_000), ("late", max(150_000, 60_000 + available))]


@pytest.mark.parametrize(("at", "marked"), [(59_999, 0), (60_000, 1), (119_999, 1), (120_000, 2), (179_999, 2), (180_000, 3), (240_000, None)])
@pytest.mark.parametrize("quiet", [False, True])
def test_a_refill_marks_only_the_candle_it_belongs_to(at: int, marked: int | None, quiet: bool) -> None:  # review round 3, R3
    # Id 3 is missing since 12:00; it arrives while 12:01 is running and may belong to the minute before or to a later one.
    noon = START - 45 * 60_000 - 11 * 3_600_000
    steady = [_t(i, noon + ms) for i, ms in ((1, -60_000), (2, 0), (4, 10_000), (5, 60_000), (6, 90_000))]
    after = [_t(i, noon + ms) for i, ms in ((7, 120_000), (8, 180_000), (9, 240_000), (10, 300_000))]
    look = [f"S {noon + 110_000}"] if quiet else []
    candles, holes, _ = _rows([*steady, _t(3, noon + at, noon + 100_000), *look, *after])
    done = {(c["open_ms"] - noon) // 60_000: c for c in candles if c["timeframe"] == "1m"}
    late = holes[1]["known_ms"]
    want = {m: m != marked or done[m]["known_ms"] < late for m in (1, 2, 3)}
    assert {m: done[m]["complete"] for m in want} == want and not done[0]["complete"]


def test_the_last_trade_again_after_it_was_forgotten() -> None:  # P4
    late = START + 1_900_000
    first = [_t(7, START - 1000), _t(8, START, qty="2"), f"S {late}"]
    for again in (_t(8, START, qty="2"), _t(8, START, late, qty="2")):
        states = _rows([*first, again, f"S {late}", _t(9, late), f"S {late}"])[2]
        assert [s["counts"] for s in states] == [_counts(), _counts(unchecked=1), _counts(unchecked=1)]
        assert states[0]["day"] == states[1]["day"]


def test_ok_needs_all_23_minutes() -> None:  # F4
    steady = {i: _t(i, START + i * 30_000) for i in range(1, 121)}  # one hour, first trade after 30 s

    def at(minutes: int, without: int | None = None) -> dict:
        now = START + minutes * 60_000
        return _rows([x for i, x in steady.items() if i <= 2 * minutes and i != without] + [f"S {now}"])[2][0]

    early = at(20)
    assert early["status"] == "LÜCKE" and early["windows"]["15m"]["complete"]
    assert [m["complete"] for m in early["minutes"]] == [False] * 4 + [True] * 19
    assert at(23)["status"] == "LÜCKE" and at(24)["status"] == "OK"
    holed = at(50, without=64)  # 18 minutes ago
    assert holed["status"] == "LÜCKE" and holed["windows"]["15m"]["complete"]
    assert [i for i, m in enumerate(holed["minutes"]) if not m["complete"]] == [4, 5]  # the gap spans 31:30 to 32:30
    assert at(56, without=64)["status"] == "OK"


def test_repeat_refill_and_contradiction_are_told_apart() -> None:  # F5
    first = [_t(100, START), _t(102, START + 2000)]
    now = f"S {START + 3000}"
    assert _rows([*first, first[0], now])[2][0]["counts"] == _counts(duplicates=1, missing_ids=1)
    _, holes, (state,) = _rows([*first, _t(101, START + 1000, START + 2500), now])
    assert state["counts"] == _counts(late=1) and state["windows"]["1m"]["trades"] == 2 and state["status"] == "LÜCKE"
    assert [(h["hole"], h["first_id"], h["last_id"], h["from_ms"], h["until_ms"]) for h in holes] == [
        ("missing", 101, 101, START, START + 2000), ("late", 101, 101, START + 1000, START + 1000)]
    for other in (_t(100, START, qty="2"), _t(100, START, maker=False), _t(100, START + 1), _line((100, START, "60001", "1", True), START)):
        done = _run([*first, other])
        assert done.returncode == 2 and "different content" in done.stderr
    late = _t(103, START + 500, START + 2500)
    assert _rows([*first, late, late, now])[2][0]["counts"] == _counts(late=1, missing_ids=1, duplicates=1)
    assert _run([*first, late, _t(103, START + 500, qty="2")]).returncode == 2
    # Forgotten ids cannot be judged any more, and that is said.
    forgotten = [*first, f"S {START + 1_900_000}", _t(103, START + 1_900_000), _t(101, START + 1000, START + 1_900_000)]
    assert _rows([*forgotten, f"S {START + 1_900_000}"])[2][-1]["counts"] == _counts(unchecked=1, missing_ids=1)


def test_a_late_trade_marks_its_own_candle_and_day() -> None:  # F6
    noon = START - 45 * 60_000 - 11 * 3_600_000
    lines = [_t(i, noon + s * 1000) for i, s in enumerate((10, 70, 130, 190), 1)]
    candles, holes, _ = _rows([*lines[:3], _t(5, noon + 90_000, noon + 130_000), lines[3]])
    assert [(c["open_ms"] - noon, c["complete"]) for c in candles if c["timeframe"] == "1m"] == [(0, False), (60_000, True), (120_000, True)]
    assert [(h["hole"], h["from_ms"] - noon, h["until_ms"] - noon) for h in holes] == [("late", 90_000, 90_000)]  # takes 12:01 back

    midnight = START + 15 * 60_000
    lines = [_t(i, midnight - 60_000 + i * 20_000) for i in range(1, 7)]
    _, _, (state,) = _rows([*lines, _t(7, midnight - 1, midnight + 60_000), f"S {midnight + 60_000}"])
    assert state["day"]["complete"] and state["counts"] == _counts(late=1)
    _, _, (state,) = _rows([*lines, _t(7, midnight, midnight + 60_000), f"S {midnight + 60_000}"])
    assert not state["day"]["complete"]


def test_a_gap_marks_the_candles_it_can_reach() -> None:
    steady = [_t(i, START + i * 30_000) for i in range(1, 41) if i not in (21, 22)]
    candles, holes, _ = _rows(steady)
    assert [(c["open_ms"] - START) // 60_000 for c in candles if c["timeframe"] == "1m" and not c["complete"]] == [0, 10, 11]
    assert [(h["first_id"], h["last_id"], h["from_ms"] - START, h["until_ms"] - START) for h in holes] == [(21, 22, 600_000, 690_000)]


def test_expired_quantities_never_overflow() -> None:  # F7
    big = "50000000"
    lines = []
    for day in range(2000):  # together 1e11, above what one 64 bit sum holds
        now = START + day * 86_400_000
        lines += [_t(day + 1, now, qty=big, maker=False), f"S {now}"]
    states = _rows(lines)[2]
    assert all(s["windows"]["15m"]["delta"] == 5e7 and s["day"]["cvd_units"] == 5 * 10**15 for s in states)


def test_status_without_data() -> None:
    assert _rows([f"S {START}"])[2][0]["status"] == "UNBEKANNT"
    assert _rows([_t(1, START), f"S {START + 15_000}"])[2][0]["status"] == "LÜCKE"
    assert _rows([_t(1, START), f"S {START + 15_001}"])[2][0]["status"] == "VERZUG"


def test_a_stall_is_a_delay_until_the_newest_trades_are_there() -> None:
    """As on 24.12.2026: silence, then old trades in a burst. Old trades alone do not end the delay."""
    now = START + 25 * 60_000
    steady = [_t(i, START + i * 1000) for i in range(1, 1501)]
    stuck = [_t(1500 + i, now + i * 1000, now + 30_000 if i <= 10 else now + 31_000) for i in range(1, 31)]
    stream = [*steady, f"S {now}", f"S {now + 15_000}", f"S {now + 15_001}", *stuck[:10], f"S {now + 30_000}", *stuck[10:], f"S {now + 31_000}"]
    states = _rows(stream)[2]
    assert [s["status"] for s in states] == ["OK", "OK", "VERZUG", "VERZUG", "OK"]


@pytest.mark.parametrize("line", [
    "T 1 {}", "X 1", "S", "S 1.5", "T 1 not json", "",
    'T 1 {"a":1,"p":"1e3","q":"1","T":1,"m":true}',
    'T 1 {"a":1,"p":"1","q":"0.000000001","T":1,"m":true}',
    'T 1 {"a":1,"p":"1","q":"0","T":1,"m":true}',
    'T 1 {"a":1,"p":"-1","q":"1","T":1,"m":true}',
    'T 1 {"a":1,"p":"nan","q":"1","T":1,"m":true}',
    'T 1 {"a":1,"p":"1","q":"99999999999999","T":1,"m":true}',
    'T 1 {"a":1,"p":"1","q":"1","T":1,"m":"true"}',
    'T 1 {"a":true,"p":"1","q":"1","T":1,"m":true}',
    # F8: times outside what Python can represent; F9: the float of this text is another decimal
    'T 1 {"a":1,"p":"1","q":"1","T":9223372036854775807,"m":true}',
    'T -1 {"a":1,"p":"1","q":"1","T":1,"m":true}',
    'T 253402300800000 {"a":1,"p":"1","q":"1","T":1,"m":true}',
    "S -1", "S -9223372036854775808", "S 253402300800000",
    'T 1 {"a":1,"p":"1","q":"67108864.00000002","T":1,"m":true}',
])
def test_what_is_not_exact_goes_back_to_python(line: str) -> None:
    done = _run([line])
    assert done.returncode == 2 and "line 1" in done.stderr


def test_going_back_in_time_and_sum_overflow_stop_the_run() -> None:
    assert _run(["S 2000", "S 1000"]).returncode == 2
    big = [_line((i, 1000 + i, "1", "50000000000", False), 0) for i in (1, 2)]
    assert _run(big).returncode == 2


@pytest.mark.parametrize("seed", range(40))
def test_order_book_matches_depth_sync(seed: int) -> None:
    rng, sync, lines, expected, valid_seen = random.Random(seed), DepthSync(), [], [], 0
    real: dict[str, dict[int, int]] = {"b": {p: 5 for p in range(980, 1000)}, "a": {p: 5 for p in range(1001, 1021)}}  # the exchange
    last, kept, at = 100, [], {}  # its last update id, older snapshots of it, the true book after each id
    levels = lambda side: [[f"{p}.5", str(q)] for p, q in side.items()]  # noqa: E731
    for _ in range(600):
        kept = [*kept[-5:], {"lastUpdateId": last, "bids": levels(real["b"]), "asks": levels(real["a"])}]
        change = {"b": [], "a": []}
        for _ in range(rng.randint(1, 4)):
            side = rng.choice("ba")
            price, qty = rng.randint(980, 999) if side == "b" else rng.randint(1001, 1020), rng.choice((0, 1, 7))
            real[side][price] = qty
            if not qty:
                del real[side][price]
            change[side].append([f"{price}.5", str(qty)])
        if rng.random() < 0.01:
            change["b"].append(["2000", "1"])  # crosses the book
        event = {"e": "depthUpdate", "U": last + 1, "u": last + rng.randint(1, 5), "pu": last, **change}
        last = event["u"]
        at[last] = [{p * 10**8 + 5 * 10**7: q * 10**8 for p, q in real[side].items()} for side in "ba"]
        steps = [] if rng.random() < 0.02 else [("E", event)]  # sometimes the event is lost
        if rng.random() < 0.01:
            steps.append(("X", None))
        if sync.needs_snapshot and rng.random() < 0.3:
            fresh = {"lastUpdateId": last, "bids": levels(real["b"]), "asks": levels(real["a"])}
            steps.append(("N", rng.choice([*kept, fresh, fresh])))
        for kind, payload in steps:
            lines.append(kind if payload is None else f"{kind} {json.dumps(payload)}")
            result = {"E": sync.on_event, "N": sync.on_snapshot, "X": lambda _: sync.invalidate()}[kind](payload)
            book = [[list(x) for x in sync.book.top(side, 100)] for side in (BID, ASK)] if sync.valid else None
            expected.append([result or {"N": "snapshot", "X": "lost"}[kind], sync.needs_snapshot, book])
            if book:
                assert [dict(map(tuple, side)) for side in book] == at[sync.last_u]
            valid_seen += book is not None
    done = _run(lines, "book")
    assert done.returncode == 0, done.stderr
    assert [json.loads(line) for line in done.stdout.splitlines()] == expected
    assert 50 < valid_seen < len(expected) - 50 and sync.counts.gaps and sync.counts.stale_snapshots
