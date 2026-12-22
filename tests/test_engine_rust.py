"""The Rust orderflow core (tools/rust/engine) must give exactly the values of the Python reference.

References: ``CandleAggregator`` for candles, ``LiveOrderflowTracker`` for windows, visibility and late trades, and exact
integer sums (``to_units``) for footprint and CVD. Skipped where the binary is not built (``cargo build --release`` in
tools/rust/engine).
"""
from __future__ import annotations

import json
import random
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.data_ingestion.aggregator import TIMEFRAME_SECONDS, CandleAggregator
from src.models.market_data import Trade
from src.orderflow.live_state import LiveOrderflowTracker
from src.research_lab.depth.book import to_units

BINARY = Path(__file__).resolve().parents[1] / "tools" / "rust" / "engine" / "target" / "release" / "tim-engine"
pytestmark = pytest.mark.skipif(not BINARY.exists(), reason="Rust engine not built")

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


def _rows(lines: list[str]) -> tuple[list[dict], list[dict]]:
    done = _run(lines)
    assert done.returncode == 0, done.stderr
    rows = [json.loads(line) for line in done.stdout.splitlines()]
    return [r for r in rows if "timeframe" in r], [r for r in rows if "schema" in r]


def _stream(seed: int, minutes: int = 75) -> list[tuple]:
    """(kind, payload) in delivery order: trades with holes, repeats, late and side-less ones, and snapshots."""
    rng = random.Random(seed)
    ms, trade_id, price, available, out = START, 1000, 6_000_000, START, []
    end, next_snapshot, trades = START + minutes * 60_000, START + 7_000, []
    while ms < end:
        ms += rng.choice((0, 0, 1, 50, 400, 1000, rng.randint(0, 9000)))
        if rng.random() < 0.002:
            ms += rng.randint(60_000, 400_000)  # quiet market: whole minutes without a trade
        while next_snapshot <= ms:
            out.append(("S", next_snapshot))
            # On a trade time as well: window edges are inclusive at the start.
            next_snapshot += rng.choice((1000, 10_000, 60_000, 0)) or max(1, ms - next_snapshot)
        trade_id += 1 if rng.random() > 0.004 else rng.randint(2, 30)
        price += rng.randint(-900, 900)
        qty = rng.choice(("0.00001000", "0.00012", "0.1", "0.20000000", "1", f"{rng.randint(1, 900_000) / 1e5:.5f}"))
        trade = (trade_id, ms, f"{price // 100}.{price % 100:02d}", qty, rng.choice((True, False, True, False, None)))
        if rng.random() < 0.003:
            trade = (trade_id, ms - rng.randint(1, 5000), *trade[2:])
        available = max(available - 200, trade[1] + rng.choice((0, 20, 300, 4000)))
        trades.append(trade)
        out.append(("T", (trade, available)))
        if rng.random() < 0.01:
            out.append(("T", (rng.choice(trades[-20:]), available)))
    out.append(("S", next_snapshot + 1000))
    return out


def _lines(stream: list[tuple]) -> list[str]:
    return [_line(*payload) if kind == "T" else f"S {payload}" for kind, payload in stream]


def _in_order(stream: list[tuple]) -> tuple[list[tuple], int, int]:
    """The trades the reference accepts (no repeats, none older than the newest), and how many it drops of each kind."""
    kept, last_id, last_ms, repeats, late = [], -1, -1, 0, 0
    for kind, payload in stream:
        if kind == "T":
            trade = payload[0]
            if trade[0] <= last_id:
                repeats += 1
                continue
            last_id = trade[0]
            if trade[1] < last_ms:
                late += 1
                continue
            last_ms = trade[1]
            kept.append(trade)
    return kept, repeats, late


def _trade(trade: tuple) -> Trade:
    return Trade("BTCUSDT", float(trade[2]), float(trade[3]), _time(trade[1]), trade[0], trade[4])


@pytest.mark.parametrize("seed", range(6))
def test_candles_and_footprint_match(seed: int) -> None:
    stream = _stream(seed)
    candles, _ = _rows(_lines(stream))
    kept, _, _ = _in_order(stream)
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


@pytest.mark.parametrize("seed", range(6))
def test_windows_match_the_live_tracker(seed: int) -> None:
    stream = _stream(10 + seed)
    _, snapshots = _rows(_lines(stream))
    tracker, expected, day_units = LiveOrderflowTracker("BTCUSDT", float(LEVEL)), [], []
    for kind, payload in stream:
        if kind == "T":
            tracker.ingest([_trade(payload[0])], available_at=_time(payload[1]))
        else:
            expected.append(tracker.snapshot(_time(payload)))
            day_units.append(tracker._minutes(payload / 1000, 23))
    assert len(snapshots) == len(expected) > 100
    for got, want, minutes in zip(snapshots, expected, day_units):
        assert got["price"] == want["price"]
        assert (None if got["last_trade_ms"] is None else _time(got["last_trade_ms"]).isoformat()) == want["last_trade_at"]
        assert got["not_yet_visible"] == want["future_trades"]
        for name, window in want["windows"].items():
            mine = got["windows"][name]
            assert {k: mine[k] for k in ("trades", "volume", "delta", "buy_share", "unknown_volume", "unknown_trades", "high", "low")} == {
                k: window[k] for k in ("trades", "volume", "delta", "buy_share", "unknown_volume", "unknown_trades", "high", "low")}
            assert (mine["known_text"], mine["unknown_text"]) == (window["side_evidence"]["known"], window["side_evidence"]["unknown"])
        assert [tuple(m) for m in got["minutes"]] == [(m["volume"], m["delta"]) for m in minutes]
        day = want["day"]
        if day["high"] is None:
            assert got["day"] is None
        else:
            assert (got["day"]["high"], got["day"]["low"]) == (day["high"], day["low"])
            # The tracker sums floats and rounds to 4 places; the engine is exact, so only that rounding may differ.
            assert got["day"]["cvd_units"] / 1e8 == pytest.approx(day["cvd"], abs=5.1e-5)
            assert got["day"]["unknown_units"] / 1e8 == pytest.approx(day["unknown_volume"], abs=5.1e-5)
    _, repeats, late = _in_order(stream)
    assert (snapshots[-1]["duplicates"], snapshots[-1]["late"]) == (repeats, late)
    assert repeats and snapshots[-1]["missing_ids"] > 0


def test_day_cvd_is_the_exact_sum_of_the_visible_trades() -> None:
    stream = _stream(99)
    _, snapshots = _rows(_lines(stream))
    kept, _, _ = _in_order(stream)
    for got in snapshots:
        if got["day"]:
            seen = [t for t in kept if got["day"]["start_ms"] <= t[1] and t[0] <= got["computed_through"]]
            assert got["day"]["cvd_units"] == sum(to_units(t[3]) * {True: -1, False: 1, None: 0}[t[4]] for t in seen)


def test_a_hole_is_never_silent() -> None:
    def trade(trade_id: int, second: int) -> str:
        return _line((trade_id, START + second * 1000, "60000", "1", True), START + second * 1000)

    steady = [trade(i, i * 30) for i in range(1, 41)]  # 20 minutes
    now = START + 1200_000
    candles, (state,) = _rows([*steady, f"S {now}"])
    assert state["status"] == "OK" and state["missing_ids"] == 0
    minute = [c for c in candles if c["timeframe"] == "1m"]
    assert [c["complete"] for c in minute] == [False] + [True] * (len(minute) - 1)  # the start may cut the first minute

    holed = steady[:20] + steady[22:]  # ids 21 and 22 missing: 00:10:30 and 00:11:00 after the start
    candles, (state,) = _rows([*holed, f"S {now}"])
    assert state["status"] == "LÜCKE" and state["missing_ids"] == 2
    assert state["day"]["complete"]  # the hole lies before midnight
    broken = [(c["open_ms"] - START) // 60_000 for c in candles if c["timeframe"] == "1m" and not c["complete"]]
    assert broken == [0, 10, 11]

    _, (state,) = _rows([*steady[:31], *steady[33:], f"S {now}"])  # ids 32 and 33 missing: after midnight
    assert not state["day"]["complete"]

    late = [*steady, _line((41, START, "1", "1", True), now)]
    _, (state,) = _rows([*late, f"S {now}"])
    assert state["status"] == "LÜCKE" and state["late"] == 1 and state["price"] == 60000
    _, (state,) = _rows([*steady, f"S {now + 121_000}"])
    assert state["status"] == "VERZUG"
    _, (state,) = _rows([f"S {now}"])
    assert state["status"] == "UNBEKANNT" and state["price"] is None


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
])
def test_what_is_not_exact_goes_back_to_python(line: str) -> None:
    done = _run([line])
    assert done.returncode == 2 and "line 1" in done.stderr


def test_going_back_in_time_and_sum_overflow_stop_the_run() -> None:
    assert _run(["S 2000", "S 1000"]).returncode == 2
    big = [_line((i, 1000 + i, "1", "50000000000", False), 0) for i in (1, 2)]
    assert _run(big).returncode == 2
