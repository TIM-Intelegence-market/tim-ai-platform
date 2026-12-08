"""CALLPLAN-1: plan, verdict, paper settlement and call filter on synthetic data (no network)."""
from __future__ import annotations

import json
from datetime import datetime

import pytest

from src.research_lab.call_plan import engine
from src.research_lab.call_plan.__main__ import calls_from_file

H = 3600


def _c(t, o, h, l, c, v=100.0):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def _uptrend_market(now=1_000_000 * H):
    """4h candles rising from 10 to ~13 with dips (swing lows), price pulled back to the value area low."""
    c4h, price = [], 10.0
    for i in range(120):
        step = 0.06 if i % 6 not in (4, 5) else -0.08
        o, c = price, price + step
        c4h.append(_c(now - (120 - i) * 4 * H, o, max(o, c) + 0.03, min(o, c) - 0.03, c))
        price = c
    last = c4h[-1]["c"]
    c1h = [_c(now - (24 - i) * H, last - 0.01 * i, last - 0.01 * i + 0.02, last - 0.01 * i - 0.02, last - 0.01 * (i + 1))
           for i in range(24)]
    price = c1h[-1]["c"]
    return {
        "symbol": "TESTUSDT",
        "now": now,
        "c4h": c4h,
        "c1h": c1h,
        "flow1h": [{"t": now - (24 - i) * H, "buy": 60.0, "sell": 40.0} for i in range(24)],
        "oi1h": [{"t": now - (24 - i) * H, "c": 1000.0 + i} for i in range(25)],
        "profile": {"poc": price + 0.05, "vah": price + 0.3, "val": price - 0.05},
        "funding": 0.0001,
        "notes": [],
    }


def test_atr_ema_swings_basics():
    candles = [_c(i, 1, 2, 0, 1) for i in range(20)]
    assert engine.atr(candles) == pytest.approx(2.0)
    assert engine.ema([1.0] * 60) == pytest.approx(1.0)
    assert engine.ema([1.0] * 10) is None
    highs, lows = engine.swings([_c(0, 1, 1, 1, 1), _c(1, 1, 2, 0, 1), _c(2, 1, 5, -1, 1), _c(3, 1, 2, 0, 1), _c(4, 1, 1, 1, 1)])
    assert highs == [5] and lows == [-1]


def test_long_plan_has_entry_below_price_stop_below_entry_and_target_at_least_min_r():
    market = _uptrend_market()
    plan = engine.build_plan(market, "LONG")
    assert plan["status"] == "plan"
    assert plan["entry"] <= plan["price"]
    assert plan["stop"] < plan["entry"] < plan["target"]
    assert plan["r_multiple"] >= engine.MIN_R
    assert abs(plan["entry"] - plan["stop"]) >= engine.STOP_MIN_ATR * plan["atr4h"] - 1e-9


def test_short_plan_is_mirrored():
    market = _uptrend_market()
    plan = engine.build_plan(market, "SHORT")
    if plan["status"] == "plan":
        assert plan["target"] < plan["entry"] < plan["stop"]
        assert plan["entry"] >= plan["price"]
    else:
        assert plan["status"] in {"kein_ziel", "stop_zu_weit"}


def test_verdict_uptrend_supports_long_and_not_short():
    market = _uptrend_market()
    long_v = engine.verdict(market, "LONG")
    short_v = engine.verdict(market, "SHORT")
    assert long_v["score"] > short_v["score"]
    assert long_v["word"] in {"traegt", "gemischt"}
    assert short_v["word"] == "traegt_nicht"
    assert {p["name"] for p in long_v["points"]} == {"Trend 4h", "Orderflow 24h", "Offene Positionen 24h", "Funding", "Lage"}


def test_crowded_funding_counts_against_the_side():
    market = _uptrend_market()
    market["funding"] = 0.002
    point = next(p for p in engine.verdict(market, "LONG")["points"] if p["name"] == "Funding")
    assert point["score"] == -1


def test_missing_data_gives_no_plan_and_no_crash():
    market = {"symbol": "X", "now": 0, "c4h": [], "c1h": [], "flow1h": [], "oi1h": [], "profile": None, "funding": None}
    assert engine.build_plan(market, "LONG")["status"] == "keine_daten"
    rec = engine.make_record({"side": "LONG"}, market)
    assert rec["grade"] == "C"
    assert "Kein eigener Plan" in engine.card(rec)


def test_side_must_be_long_or_short():
    with pytest.raises(ValueError):
        engine.build_plan(_uptrend_market(), "BUY")


def _record(entry=10.0, stop=9.0, target=12.0, created=0, side="LONG"):
    return {"id": "x", "created": created,
            "plan": {"status": "plan", "side": side, "entry": entry, "stop": stop, "target": target}}


def test_play_target_hit_counts_costs():
    c1h = [_c(H, 10.5, 10.6, 9.9, 10.2), _c(2 * H, 10.2, 12.1, 10.1, 12.0)]
    out = engine.play(_record(), c1h)
    assert out["result"] == "ziel"
    assert out["fill"] == 10.0
    assert out["r"] == pytest.approx((2.0 - 0.01) / 1.0)


def test_play_stop_wins_when_both_in_same_candle():
    c1h = [_c(H, 10.5, 10.6, 9.9, 10.2), _c(2 * H, 10.2, 12.5, 8.5, 10.0)]
    assert engine.play(_record(), c1h)["result"] == "stop"


def test_play_stop_on_fill_candle():
    c1h = [_c(H, 10.5, 10.6, 8.9, 9.0)]
    out = engine.play(_record(), c1h)
    assert out["result"] == "stop" and out["r"] < -1


def test_play_gap_below_entry_fills_at_open():
    c1h = [_c(H, 9.5, 9.6, 9.4, 9.5), _c(2 * H, 9.5, 12.0, 9.4, 12.0)]
    out = engine.play(_record(), c1h)
    assert out["fill"] == 9.5 and out["result"] == "ziel"


def test_play_not_triggered_after_24h_and_open_before():
    never = [_c(i * H, 11, 11.5, 10.5, 11) for i in range(1, 26)]
    assert engine.play(_record(), never)["result"] == "nicht_ausgeloest"
    assert engine.play(_record(), never[:5]) is None


def test_play_time_exit_after_72h():
    c1h = [_c(H, 10.5, 10.6, 9.9, 10.2)] + [_c(H + i * H, 10.4, 10.6, 10.3, 10.4) for i in range(1, 80)]
    out = engine.play(_record(), c1h)
    assert out["result"] == "zeit"


def test_play_short():
    c1h = [_c(H, 9.5, 10.1, 9.4, 9.8), _c(2 * H, 9.8, 9.9, 7.9, 8.0)]
    out = engine.play(_record(entry=10.0, stop=11.0, target=8.0, side="SHORT"), c1h)
    assert out["result"] == "ziel" and out["r"] > 1.9


def test_report_groups_by_verdict():
    plan = {"kind": "plan", "id": "a", "symbol": "XUSDT", "side": "LONG", "verdict": {"word": "traegt"}, "grade": "B"}
    res = {"kind": "result", "id": "a", "outcome": {"result": "ziel", "r": 2.0}}
    out = engine.report([plan, res])
    assert out["by_verdict"]["traegt"] == {"n": 1, "sum_r": 2.0, "avg_r": 2.0}


def test_author_comparison():
    plan = {"status": "plan", "side": "LONG", "price": 10.0, "stop": 9.0}
    text = engine.compare_author(plan, {"entry": 10.0, "stop": 9.5, "target": 11.0})
    assert "2,0 R" in text and "enger" in text
    assert engine.compare_author(plan, {}) is None


def test_calls_filter_keeps_altcoins_with_direction_only(tmp_path):
    def call(mid, symbol, bias, levels=(), posted="2026-12-06T10:00:00+00:00"):
        return {"message_id": mid, "posted_at": posted, "author": "Autor A",
                "guidance": {"symbol": symbol, "bias": bias, "levels": list(levels)}}

    data = {"calls": [
        call("1", "SOLANA", "LONG", [{"role": "LEVEL", "value": "65", "ambiguous": True}]),
        call("2", "BTC", "SHORT"),
        call("3", "OFF", "SHORT"),
        call("4", "HNT", None),
        call("5", "MOVR", "LONG", [{"role": "STOP", "value": "1.5"}]),
        call("6", "NEAR", "LONG", posted="2026-11-01T10:00:00+00:00"),
        call("7", "HYPE", "LONG"),
    ]}
    path = tmp_path / "calls.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    since = datetime.fromisoformat("2026-11-15T00:00:00+00:00").timestamp()  # keeps 06.12., drops 01.11.
    calls, skipped = calls_from_file(path, since, seen={"extern:7"})
    coins = [(c["coin"], c["side"]) for c in calls]
    assert coins == [("SOL", "LONG"), ("MOVR", "LONG")]
    assert calls[0].get("entry") is None  # ambiguous level dropped
    assert calls[1]["stop"] == 1.5
    assert len(skipped) == 3
