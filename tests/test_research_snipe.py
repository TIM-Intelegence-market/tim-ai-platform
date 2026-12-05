"""SNIPE-1: day card, grab, setup card, paper play and the append-only log."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.research_lab.ki_filter.decide import read_log
from src.research_lab.snipe import engine

DAY0 = 1_795_392_000 - 1_795_392_000 % 86400          # a UTC midnight
T0 = DAY0 - 100 * 900                                   # 100 candles yesterday, 20 today
N = 120


def candle(i: int, o: float, h: float, low: float, c: float, volume: float = 100.0, closed: bool = True) -> dict:
    return {"time": T0 + i * 900, "open": o, "high": h, "low": low, "close": c, "volume": volume, "closed": closed}


def flat(n: int = N - 1) -> list[dict]:
    """Calm market around 60.5k (range 100), drifting down to 60.3k in the last 4 hours."""
    out = []
    for i in range(n):
        mid = 60500.0 if i < n - 16 else 60500.0 - (i - (n - 16)) * 12
        out.append(candle(i, mid, mid + 50, mid - 50, mid))
    return out


def grab_candle(volume: float = 300.0, low: float = 59850.0, close: float = 60060.0, high: float = 60300.0) -> dict:
    return candle(N - 1, 60250, high, low, close, volume)


def model(candles: list[dict], day_val: bool = True, delta: float = -80.0, big_sell: float = 120.0, extra: list | None = None) -> dict:
    drawings = [
        {"group": "gamma", "label": "Opt Put Wall", "price": 60000.0},
        {"group": "gamma_ob", "label": "Gamma-Zone Put Wall", "price": 60000.0, "band": [59950.0, 60050.0]},
        {"group": "week", "label": "1W VAL", "price": 59990.0},
        {"group": "day", "label": "1D VAH", "price": 61500.0},
        {"group": "month", "label": "1M VAH", "price": 61520.0},
        {"group": "gamma", "label": "Opt Call Wall", "price": 62300.0},
        {"group": "gamma_ob", "label": "Gamma-Zone Call Wall", "price": 62300.0, "band": [62250.0, 62350.0]},
        {"group": "week", "label": "1W VAH", "price": 62320.0},
    ] + ([{"group": "day", "label": "1D VAL", "price": 60010.0}] if day_val else []) + (extra or [])
    last = candles[-1]
    return {"candles": candles, "drawings": drawings,
            "footprint": {"step": 10.0, "bars": [{"time": last["time"], "delta": delta, "levels": []}]},
            "bubbles": {"items": [{"time": last["time"] + 120, "price": 59900.0, "quantity": big_sell, "side": -1, "venue": "binance"}]},
            "funding": {"points": []}}


def now_after(candles: list[dict]) -> float:
    return candles[-1]["time"] + 900 + 60


def test_day_card_counts_independent_reasons():
    c = flat() + [grab_candle()]
    card = engine.day_card(model(c), c)
    put = next(z for z in card["zones"] if z["low"] <= 60000 <= z["high"])
    assert put["reasons"] == ["Optionen", "Vortag", "Woche"]       # Put Wall + gamma zone count once
    assert all(len(z["reasons"]) >= engine.MIN_REASONS for z in card["zones"])
    assert len(card["zones"]) <= engine.CARD_MAX
    assert card["bias"] == "SHORT"                                  # below yesterday's middle and below 4 h ago


def test_grab_with_orderflow_makes_a_setup(tmp_path: Path):
    c = flat() + [grab_candle()]
    log = tmp_path / "snipe.jsonl"
    out = engine.run(model(c), log, now=now_after(c))
    setup = out["setup"]
    assert setup["action"] == "LONG"
    plan = setup["plan"]
    assert plan["entry"] == 60060.0                                 # limit at the close back in the zone, not in the wick
    assert plan["stop"] < 59850.0                                   # behind the grab low plus the day's noise
    assert plan["target1"] > 61400 and plan["target2"] > 62200
    assert plan["rr1"] >= engine.MIN_RR
    assert plan["note"] == "B"                                      # three reasons, but against the day bias
    assert plan["leverage"] <= engine.MAX_LEVERAGE
    assert "Liquidität unter der Zone geholt" in setup["reason"] and "120 BTC" in setup["reason"]
    records = read_log(log)                                         # hash chain intact
    assert [r["kind"] for r in records] == ["card", "decision"]
    again = engine.run(model(c), log, now=now_after(c) + 30)
    assert again["setup"] is None and again["waiting"] == "Papier-Trade offen"


def test_grab_without_volume_is_only_a_skip(tmp_path: Path):
    c = flat() + [grab_candle(volume=110.0)]
    log = tmp_path / "snipe.jsonl"
    out = engine.run(model(c), log, now=now_after(c))
    assert out["setup"] is None and out["skip"]["problem"] == "Grab ohne Orderflow-Beweis"
    assert engine.open_trade(read_log(log)) is None


def test_grab_without_big_orders_or_counter_delta_is_a_skip(tmp_path: Path):
    c = flat() + [grab_candle()]
    out = engine.run(model(c, delta=40.0, big_sell=10.0), tmp_path / "s.jsonl", now=now_after(c))
    assert out["skip"]["problem"] == "Grab ohne Orderflow-Beweis"


def test_two_reasons_against_the_day_is_note_c(tmp_path: Path):
    c = flat() + [grab_candle()]
    out = engine.run(model(c, day_val=False), tmp_path / "s.jsonl", now=now_after(c))
    assert out["setup"] is None and out["skip"]["problem"].startswith("Note C")


def test_close_beyond_the_zone_is_no_grab(tmp_path: Path):
    c = flat() + [grab_candle(close=59880.0)]
    out = engine.run(model(c), tmp_path / "s.jsonl", now=now_after(c))
    assert out["setup"] is None and "skip" not in out


def test_zone_broken_today_is_left_out():
    c = flat()
    c[110] = candle(110, 60100, 60120, 59800, 59850)
    c[111] = candle(111, 59850, 59900, 59800, 59860)                 # two closes below: broken
    c.append(grab_candle())
    zone = next(z for z in engine.all_zones(model(c), c) if z["low"] <= 60000 <= z["high"])
    assert engine.broken(zone, c) == "unten"
    found = engine.find(model(c), [], now_after(c))
    assert found.get("why") == "Zone heute gebrochen"


def test_stale_or_running_candle_is_not_used():
    c = flat() + [grab_candle()]
    assert engine.find(model(c), [], now_after(c) + 3600)["why"] == "Kerzen veraltet"
    running = c[:-1] + [{**grab_candle(), "closed": False}]      # the grab candle still running: not looked at
    found = engine.find(model(running), [], running[-1]["time"] + 60)
    assert "zone" not in found and found["why"] == "kein Grab an einer Kartenzone"


def decision(entry=60000.0, stop=59700.0, t1=60600.0, t2=61200.0, action="LONG") -> dict:
    return {"id": "snipe-x", "action": action, "candle": T0, "candle_epoch": T0 + 900,
            "plan": {"entry": entry, "stop": stop, "target1": t1, "target2": t2, "risk_usdt": 10.0}}


def bars(*rows) -> list[dict]:
    return [candle(i + 1, *row) for i, row in enumerate(rows)]


def test_play_half_at_target1_rest_at_target2():
    c = bars((60100, 60120, 59990, 60050), (60050, 60650, 60040, 60600), (60600, 61250, 60550, 61200))
    out = engine.play(decision(), c)
    assert out["outcome"] == "Ziel 2" and out["exits"] == [[0.5, 60600.0], [0.5, 61200.0]]
    assert out["r_gross"] == pytest.approx((0.5 * 600 + 0.5 * 1200) / 300)
    assert out["r"] == pytest.approx(out["r_gross"] - 60000 * 0.001 / 300, abs=1e-3)


def test_play_stop_first_and_gap():
    both = bars((60100, 60120, 59990, 60050), (60050, 60700, 59600, 60000))
    assert engine.play(decision(), both)["outcome"] == "Stop"
    gap = bars((60100, 60120, 59990, 60050), (59500, 59600, 59400, 59500))
    out = engine.play(decision(), gap)
    assert out["exits"][0][1] == 59500.0 and out["r_gross"] < -1      # gap below the stop exits at the open


def test_play_stop_after_target1():
    c = bars((60100, 60120, 59990, 60050), (60050, 60650, 60040, 60600), (60600, 60610, 59650, 59700))
    out = engine.play(decision(), c)
    assert out["outcome"] == "Stop nach Ziel 1"
    assert out["r_gross"] == pytest.approx((0.5 * 600 - 0.5 * 300) / 300)


def test_play_missed_and_not_filled():
    ran = bars((60100, 60700, 60050, 60650))
    assert engine.play(decision(), ran)["outcome"] == "weggelaufen"
    never = bars(*[(60100, 60200, 60050, 60100)] * engine.FILL_BARS)
    assert engine.play(decision(), never)["outcome"] == "nicht gefüllt"
    assert engine.play(decision(), never[:3]) is None


def test_play_time_stop_and_funding():
    calm = bars(*[(60010, 60050, 59990, 60000)] * engine.TIME_STOP_BARS)
    out = engine.play(decision(), calm)
    assert out["outcome"] == "Zeitstopp" and out["bars"] == engine.TIME_STOP_BARS
    c = bars((60100, 60120, 59990, 60050), (60050, 60650, 60040, 60600), (60600, 61250, 60550, 61200))
    funding = [[T0 + 2 * 900 + 1, 0.01]]                            # one settlement while fully open
    out = engine.play(decision(), c, funding)
    assert out["funding_r"] == pytest.approx(0.0001 * 60000 / 300, abs=1e-4)


def test_short_mirror():
    c = bars((59900, 60010, 59880, 59950), (59950, 59960, 59350, 59400), (59400, 59450, 58750, 58800))
    out = engine.play(decision(entry=60000, stop=60300, t1=59400, t2=58800, action="SHORT"), c)
    assert out["outcome"] == "Ziel 2" and out["r_gross"] == pytest.approx(3.0)


def test_settle_appends_result_and_report(tmp_path: Path):
    c = flat() + [grab_candle()]
    log = tmp_path / "snipe.jsonl"
    engine.run(model(c), log, now=now_after(c))
    rest = [candle(N, 60100, 60150, 60040, 60100), candle(N + 1, 60100, 61600, 60090, 61550),
            candle(N + 2, 61550, 62400, 61500, 62350)]                       # fills, target 1, target 2
    later = c + rest
    out = engine.run(model(later), log, now=now_after(later))
    assert out["results"] and out["results"][0]["outcome"] == "Ziel 2"
    rep = engine.report(read_log(log))
    assert rep["setups"] == 1 and rep["trades"] == 1 and rep["open"] == 0 and rep["sum_r"] > 0


def test_time_stop_ignores_the_high_before_the_fill():
    c = bars((60200, 60500, 60000, 60010), *[(60010, 60050, 59990, 60000)] * (engine.TIME_STOP_BARS - 1))
    assert engine.play(decision(), c)["outcome"] == "Zeitstopp"


def test_gap_or_missing_first_candle_is_data_missing():
    c = bars((60100, 60120, 59990, 60050), (60050, 60100, 60000, 60050))
    assert engine.play(decision(), c[1:])["outcome"] == "Daten fehlen"
    gap = [c[0], {**c[1], "time": c[1]["time"] + 900}]
    assert engine.play(decision(), gap)["outcome"] == "Daten fehlen"


def test_target1_and_target2_in_one_candle_takes_only_target1():
    c = bars((60100, 60120, 59990, 60050), (60050, 61300, 60040, 61200), (61200, 61300, 61150, 61250))
    out = engine.play(decision(), c)
    assert out["outcome"] == "Ziel 2" and out["exits"][0] == [0.5, 60600.0]
    one = bars((60100, 60120, 59990, 60050), (60050, 61300, 60040, 61200))
    assert engine.play(decision(), one) is None                     # rest still running after target 1


def test_no_target2_takes_all_at_target1_and_hold_limit():
    c = bars((60100, 60120, 59990, 60050), (60050, 60650, 60040, 60600))
    out = engine.play(decision(t2=None), c)
    assert out["outcome"] == "Ziel 1" and out["exits"] == [[1.0, 60600.0]]
    slow = bars((60100, 60120, 59990, 60050), *[(60200, 60250, 60150, 60200)] * engine.HOLD_BARS)
    out = engine.play(decision(), slow)
    assert out["outcome"] == "Zeit" and out["bars"] == engine.HOLD_BARS


def test_short_grab_above_a_zone():
    c = []
    for i in range(N - 1):
        mid = 61000.0 if i < N - 17 else 61000.0 + (i - (N - 17)) * 12
        c.append(candle(i, mid, mid + 50, mid - 50, mid))
    c.append(candle(N - 1, 61150, 61650, 61100, 61400, 300.0))      # wick above the 61.5k zone, close back below
    m = model(c, big_sell=0.0, delta=90.0)                           # buyers pushed and got nowhere
    found = engine.find(m, [], now_after(c))
    assert found["hit"]["direction"] == "SHORT" and found["hit"]["evidence"]["gegen_delta"]
    assert found["plan"]["stop"] > 61650 and found["plan"]["target1"] < 61400
    assert found["problem"].startswith("Note C")                    # two reasons against a rising day: not taken


def test_bubble_with_bad_time_is_ignored():
    c = flat() + [grab_candle()]
    m = model(c)
    m["bubbles"]["items"].append({"time": "kaputt", "quantity": 500.0, "side": -1})
    assert engine._big(m, c[-1], -1) == 120.0
