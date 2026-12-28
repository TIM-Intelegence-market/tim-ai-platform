"""Monkey Bands: order book weight in four bands around the price (src/dashboard/monkey_bands.py)."""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.dashboard import monkey_bands as mb

T0 = 1_798_452_000  # a full hour


def _book(bid_qty: float, ask_qty: float, reach: float = 12.0) -> mb.Books:
    steps = [i / 10 for i in range(1, int(reach * 10) + 1)]
    return [(1000 * (1 - s / 100), bid_qty) for s in steps], [(1000 * (1 + s / 100), ask_qty) for s in steps]


def _answers(bid_qty: float, ask_qty: float) -> dict[str, object]:
    """The same book in the shape of each exchange."""
    bids, asks = _book(bid_qty, ask_qty)
    b, a = [[str(p), str(q)] for p, q in bids], [[str(p), str(q)] for p, q in asks]
    return {
        "api.binance.com": {"bids": b, "asks": a},
        "api.exchange.coinbase.com": {"bids": [[*r, 1] for r in b], "asks": [[*r, 1] for r in a]},
        "api.kraken.com": {"result": {"bids": [{"price": p, "qty": q} for p, q in b], "asks": [{"price": p, "qty": q} for p, q in a]}},
        "api-pub.bitfinex.com": [[p, 1, q] for p, q in bids] + [[p, 1, -q] for p, q in asks],
        "api.bybit.com": {"result": {"b": b, "a": a}},
        "www.okx.com": {"data": [{"bids": b, "asks": a}]},
    }


def _fetch(answers: dict[str, object]):
    def fetch(url: str) -> object:
        answer = answers[url.split("/")[2]]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return fetch


def test_band_sums_count_usd_between_the_edges_and_only_as_far_as_both_sides_reach() -> None:
    bids, asks = _book(2, 1)
    sums = mb.band_sums(bids, asks)
    assert sums["mid"] == pytest.approx(1000) and sums["reach"] == 12
    bid, ask = sums["bands"][0]
    assert bid == pytest.approx(2 * sum(1000 * (1 - i / 1000) for i in range(11, 26)), rel=0.08)  # 1 to 2.5 %
    assert ask == pytest.approx(sum(1000 * (1 + i / 1000) for i in range(11, 26)), rel=0.08)
    # the ask side ends at 3 %: band 2 stops there on both sides, bands 3 and 4 have no reading instead of "only bids"
    short = mb.band_sums(bids, [level for level in asks if level[0] <= 1030.0001])
    assert short["reach"] == 3 and short["bands"][2:] == [None, None]
    assert short["bands"][1][0] / short["bands"][1][1] == pytest.approx(2, rel=0.15)


@pytest.mark.parametrize("bids, asks", [([], [(1.0, 1.0)]), ([(101.0, 1.0)], [(100.0, 1.0)]), ([(99.0, 0.0)], [(100.0, 1.0)])])
def test_an_empty_or_crossed_book_is_refused(bids: mb.Levels, asks: mb.Levels) -> None:
    with pytest.raises(ValueError):
        mb.band_sums(bids, asks)


def test_strength_uses_the_thresholds_of_the_band_and_side() -> None:
    assert [mb.strength(r, 0) for r in (0.29, 0.30, 0.45, 0.63, -0.24, -0.25, -0.45, -0.60)] == [0, 1, 2, 3, 0, -1, -2, -3]
    assert mb.strength(0.15, 3) == 1 and mb.strength(0.15, 2) == 0
    assert mb.strength(None, 0) == 0 and mb.strength(0.0, 0) == 0


def test_a_reading_adds_up_all_six_exchanges_and_survives_a_restart(tmp_path: Path) -> None:
    bands = mb.MonkeyBands(tmp_path, _fetch(_answers(3, 1)), lambda: T0)
    assert bands.read() and not bands.errors
    row = json.loads((tmp_path / f"BTCUSDT-{datetime.fromtimestamp(T0, UTC):%Y-%m}.jsonl").read_text())
    assert [band[2] for band in row["bands"]] == [6, 6, 6, 6] and row["mid"] == 1000
    assert bands.rows[0][1][0] == pytest.approx(0.5, abs=0.05)
    with next(tmp_path.glob("*.jsonl")).open("a") as file:
        file.write('{"t": 17')  # cut off by a crash
    again = mb.MonkeyBands(tmp_path, _fetch(_answers(3, 1)), lambda: T0 + 60)
    again.load()
    assert again.store() == bands.store()
    assert again.read()  # the next reading starts a line of its own
    third = mb.MonkeyBands(tmp_path, clock=lambda: T0 + 90)
    third.load()
    assert third.store() == again.store() and len(third.rows) == 2


def test_a_reading_carries_the_time_of_the_last_answer(tmp_path: Path) -> None:
    now, fetch = [float(T0 - 5)], _fetch(_answers(3, 1))

    def slow(url: str) -> object:
        now[0] = T0 + 20.0
        return fetch(url)

    bands = mb.MonkeyBands(tmp_path, slow, lambda: now[0])
    assert bands.read() and bands.rows[0][0] == T0 + 20  # not in the candle that closed at T0


def test_a_clock_set_back_keeps_the_readings_in_order(tmp_path: Path) -> None:
    now = [T0 + 100.0]
    answers = _answers(3, 1)
    bands = mb.MonkeyBands(tmp_path, _fetch(answers), lambda: now[0])
    assert bands.read()
    now[0], answers["api.binance.com"] = T0 + 50.0, TimeoutError("slow")
    assert bands.read() and [row[0] for row in bands.rows] == [T0 + 50, T0 + 100]
    assert bands.rows[0][2] == (5,) * 4  # the failed exchange's reading is from "later" and does not count
    now[0] = T0 + 110.0
    assert bands.read() and bands.rows[-1][2] == (5,) * 4  # nor does it come back once the clock gets there


def test_the_same_distance_counts_on_both_sides() -> None:
    sums = mb.band_sums([(999.0, 1.0), (989.0, 1.0)], [(1001.0, 1.0), (1011.0, 1.0)])
    assert sums["bands"][0] == [989, 1011]


def test_a_band_never_rests_on_one_exchange(tmp_path: Path) -> None:
    answers = _answers(3, 1)
    bids, asks = _book(3, 1, 4.0)
    short = {"bids": bids, "asks": asks}
    answers.update({"api.binance.com": short, "api.exchange.coinbase.com": short, "api.bybit.com": {"result": {"b": bids, "a": asks}},
                    "www.okx.com": {"data": [short]}, "api-pub.bitfinex.com": [[p, 1, q] for p, q in bids] + [[p, 1, -q] for p, q in asks]})
    bands = mb.MonkeyBands(tmp_path, _fetch(answers), lambda: T0)
    assert bands.read() and bands.rows[-1][2] == (6, 6, 0, 0) and bands.rows[0][1][2:] == (None, None)


def test_the_open_candle_shows_no_old_reading() -> None:
    store = _store((T0 + 10, 0.5))
    assert mb.chart_bands(store, _candles(1), 3600, "BTCUSDT", _at(T0 + 200))["now"][0]["strength"] == 2
    old = mb.chart_bands(store, _candles(1), 3600, "BTCUSDT", _at(T0 + 3500))
    assert old["now"] is None and old["points"] == []
    # the candles stopped coming: the closed candle keeps its reading, but it is not the present
    stale = mb.chart_bands(store, _candles(1), 3600, "BTCUSDT", _at(T0 + 7200))
    assert stale["now"] is None and len(stale["points"]) == 1
    # nor right after the close, when a newer reading exists that belongs to the candle that is still missing
    late = _store((T0 + 10, 0.5), (T0 + 3610, -0.7))
    for seconds in range(260, 8000, 20):
        assert mb.chart_bands(late, _candles(1), 3600, "BTCUSDT", _at(T0 + seconds))["now"] is None


def test_the_exchanges_belong_to_the_reading_that_is_shown() -> None:
    store = _store((T0 + 3590, 0.5), (T0 + 3610, 0.7))  # six exchanges, then two in the candle still missing
    model = mb.chart_bands(store, _candles(1), 3600, "BTCUSDT", _at(T0 + 3620))
    assert model["now"][0]["ratio"] == 0.5 and model["venues"][0] == 6


def test_a_month_ends_with_the_calendar() -> None:
    february, march = (int(datetime(2027, m, 1, tzinfo=UTC).timestamp()) for m in (2, 3))
    store = _store((march - 60, 0.5), (march + 3600, -0.7))
    model = mb.chart_bands(store, [{"time": february, "close": 1.0}], 31 * 86_400, "BTCUSDT", _at(march + 3700))
    assert [p[2] for p in model["points"]] == [2] and model["now"] is None


def test_a_failed_exchange_keeps_its_last_reading_for_ten_minutes_then_drops_out(tmp_path: Path) -> None:
    now, answers = [float(T0)], _answers(1, 1)
    bands = mb.MonkeyBands(tmp_path, _fetch(answers), lambda: now[0])
    assert bands.read()
    answers["api.kraken.com"] = TimeoutError("slow")
    now[0] += 120
    assert bands.read() and bands.rows[-1][2] == (6,) * 4 and list(bands.errors) == ["kraken"]
    now[0] += 600
    assert bands.read() and bands.rows[-1][2] == (5,) * 4
    for host in answers:
        answers[host] = TimeoutError("offline")
    now[0] += 120
    assert not bands.read() and len(bands.rows) == 3  # nothing fresh: no reading instead of an old one


def _candles(n: int, step: int = 3600) -> list[dict[str, float]]:
    return [{"time": T0 + i * step, "close": 1000.0 + i} for i in range(n)]


def _store(*rows: tuple[int, float], venues: tuple[int, ...] = (6, 2, 5)) -> dict:
    return {"symbol": "BTCUSDT", "rows": [(t, (r, None, None, None), (venues[i % 3], 0, 0, 0)) for i, (t, r) in enumerate(rows)]}


def _at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def test_a_candle_takes_the_last_reading_before_its_close() -> None:
    store = _store((T0 + 100, 0.1), (T0 + 3590, 0.5), (T0 + 3600, -0.7), (T0 + 7190, 0.31))
    model = mb.chart_bands(store, _candles(3), 3600, "BTCUSDT", _at(T0 + 7500))
    assert model["points"] == [[T0, 1000.0, 2, 0, 0, 0], [T0 + 3600, 1001.0, 1, 0, 0, 0]]
    assert model["now"] is None  # the open candle has no reading yet
    assert model["since"].startswith(_at(T0 + 100).isoformat()[:16])
    assert mb.chart_bands(store, _candles(3), 3600, "ETHUSDT", _at(T0 + 7500)) is None
    assert mb.chart_bands({}, _candles(3), 3600, "BTCUSDT", _at(T0 + 7500)) is None


def test_after_a_flip_the_band_stays_dark_for_two_candles() -> None:
    store = _store(*((T0 + i * 3600 + 3590, r) for i, r in enumerate((0.5, -0.5, -0.5, -0.5, -0.5))))
    model = mb.chart_bands(store, _candles(5), 3600, "BTCUSDT", _at(T0 + 5 * 3600))
    assert [(p[0] - T0) // 3600 for p in model["points"]] == [0, 3, 4]
    assert [p[2] for p in model["points"]] == [2, -2, -2]
    assert model["now"][0] == {"ratio": -0.5, "strength": -2, "flipped": False} and model["now"][1] == {"ratio": None, "strength": 0, "flipped": False}


def test_one_minute_candles_share_a_reading_but_not_an_old_one() -> None:
    model = mb.chart_bands(_store((T0 + 50, 0.5)), _candles(8, 60), 60, "BTCUSDT", _at(T0 + 480))
    assert [(p[0] - T0) // 60 for p in model["points"]] == [0, 1, 2, 3]


def test_the_loop_goes_on_after_an_error() -> None:
    state, calls = SimpleNamespace(lock=threading.Lock(), monkey_bands={}), []

    async def go() -> None:
        stop = asyncio.Event()

        def read() -> bool:
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full")
            loop.call_soon_threadsafe(stop.set)
            return True

        loop = asyncio.get_running_loop()
        bands = SimpleNamespace(load=lambda: None, read=read, store=lambda: {"rows": [1]}, errors={}, clock=lambda: 109.9)
        await asyncio.wait_for(mb.run(state, stop, bands=bands), 10)

    asyncio.run(go())
    assert len(calls) == 2 and state.monkey_bands == {"rows": [1]}
