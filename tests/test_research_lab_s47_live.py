"""S47 live: the live recorder writes the same footprint as the S42 loader; the runner logs signals and results."""
from __future__ import annotations

import gzip
import json
import random
from datetime import date, timedelta

import pytest

from src.research_lab.studies import s47, s47_live
from src.research_lab.studies.s40_daten import _day_ms
from src.research_lab.studies.s42_daten import footprint_day


def _trades(d, seed=3, n=4320, override=None):
    rng = random.Random(seed)
    s = _day_ms(d)
    out = []
    for k in range(n):
        ts = s + k * 20_000
        phase = (k % 1080) / 1080
        px = 50_000 + 500 * (1 - 4 * abs(phase - 0.5)) * (1 if (k // 1080) % 2 else -1) + rng.uniform(-5, 5)
        q, side = 1.0 + rng.random(), 1 if rng.random() < 0.5 else -1
        if override:
            px, q, side = override(d, k, px, q, side)
        out.append((ts, px, q, side))
    return out


def test_live_recorder_matches_s42_footprint(tmp_path):
    d = date(2020, 6, 1)   # the comparison day only checks the arithmetic; the recorder itself never checks dates
    trades = _trades(d, n=500)
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    for i, (ts, p, q, side) in enumerate(trades):
        rec.add(i + 1, ts, p, q, side == -1)
    rec.save()
    got = json.loads(gzip.decompress((tmp_path / "fp" / "BTCUSDT" / f"{d}.json.gz").read_bytes()))
    want = footprint_day(trades, d)
    assert got["m1"] == want["m1"] and got["b30"] == want["b30"] and got["w"] == want["w"]
    rec2 = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])   # restart resumes from the saved id
    assert rec2.next_id == len(trades) + 1


def test_recorder_notes_id_gap_and_skips_unknown_side(tmp_path):
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    rec.add(1, _day_ms(date(2026, 12, 7)), 100.0, 1.0, True)
    rec.add(5, _day_ms(date(2026, 12, 7)) + 1000, 100.0, 1.0, None)
    assert rec.gaps and rec.gaps[0]["resume_id"] == 5 and rec.next_id == 6
    assert rec.days["2026-12-07"]["n"] == 1


def test_live_reader_refuses_old_days(tmp_path):
    with pytest.raises(ValueError):
        s47_live.read_live_day(tmp_path, date(2025, 6, 1))
    with pytest.raises(ValueError):
        s47.Market(tmp_path, date(2026, 12, 1), date(2026, 12, 2))   # after 2025 only with the live reader


def test_final_waits_for_hold_or_exit():
    t = {"legs": [("ZIEL", 1.0), ("ZEIT", 1.0)], "entry_ms": 0}
    assert not s47_live._final(t, 60_000)
    assert s47_live._final(t, s47.HOLD_MINUTES * 60_000)
    assert s47_live._final({"legs": [("STOP", 1.0), ("STOP", 1.0)], "entry_ms": 0}, 60_000)


def test_step_logs_signal_then_result(tmp_path, monkeypatch):
    """Three live days with a sweep below the value area on day 3; the runner logs it and settles it later."""
    monkeypatch.setattr(s47, "BREAK_PAUSE_MS", 0)
    first = date(2026, 12, 3)
    day3 = first + timedelta(days=2)

    def sweep(d, k, px, q, side):
        if d == day3 and 600 <= k < 615:
            return (49_300.0 - (k - 600), 40.0, -1) if k - 600 < 9 else (49_900.0, 80.0, 1)
        return px, q, side
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    i = 0
    for d in (first, first + timedelta(days=1), day3):
        for ts, p, q, side in _trades(d, override=sweep):
            if d == day3 and ts > _day_ms(day3) + 3_600_000 * 3:
                break
            i += 1
            rec.add(i, ts, p, q, side == -1)
    rec.save()
    st = json.loads((tmp_path / "state.json").read_text())
    st_runner = {"last_done_end": _day_ms(day3)}   # pretend the runner was already live since midnight
    (tmp_path / "runner.json").write_text(json.dumps(st_runner))
    now = st["last_ms"] + 30_000
    out = s47_live.step(tmp_path, now)
    log = s47_live.read_log(tmp_path / "journal.jsonl")
    sigs = [r for r in log if r["kind"] == "signal"]
    assert out["signals"] >= 1 and {r["variant"] for r in sigs} == set(s47_live.VARIANTS)
    assert all(r["bar_end_ms"] > _day_ms(day3) for r in sigs)          # nothing from before the runner was live
    again = s47_live.step(tmp_path, now + 60_000)                       # same data: no new signal, no double count
    assert again["signals"] == 0
    log = s47_live.read_log(tmp_path / "journal.jsonl")
    done = [r for r in log if r["kind"] == "ergebnis"]
    assert len({r["signal_hash"] for r in done}) == len(done)
    rep = s47_live.report(tmp_path / "journal.jsonl")
    assert "A/HAUPT" in rep


def test_restart_after_crash_between_day_file_and_state(tmp_path):
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    t0 = _day_ms(date(2026, 12, 7))
    for i in range(1, 11):
        rec.add(i, t0 + i * 1000, 100.0, 1.0, False)
    rec.save()
    st = json.loads((tmp_path / "state.json").read_text())
    st["next_id"] = 4                       # state older than the day file (crash in between)
    (tmp_path / "state.json").write_text(json.dumps(st))
    again = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    assert again.next_id == 11
    again.add(5, t0 + 5000, 100.0, 1.0, False)   # an old id is not counted twice
    assert again.days["2026-12-07"]["n"] == 10


def test_v1_nah_limit_one_tick_passive_from_last_close():
    from array import array
    m = s47.Market.__new__(s47.Market)
    m.t0, m.n = 0, 3
    m.mo, m.mh, m.ml, m.mc = (array("d", [100.0, 101.0, 102.0]) for _ in range(4))
    m.mvalid = bytearray([1, 1, 1])
    v = s47_live.VARIANTS["V1_NAH"]
    sig = {"setup": "BASE", "dir": -1, "end": 2 * s47.M1_MS, "stop": 103.0, "limit": 105.0, "va": {}}
    assert s47_live._variant_sig(m, sig, v)["limit"] == 101.0 + s47.TICK     # short: sell above the last close
    assert s47_live._variant_sig(m, {**sig, "dir": 1}, v)["limit"] == 101.0 - s47.TICK
    assert s47_live._variant_sig(m, sig, s47_live.VARIANTS["HAUPT"]) is sig
    assert "V1_LIMIT" not in s47_live.VARIANTS


def _results(log, setup, nets, variant="HAUPT"):
    records = s47_live.read_log(log)
    for i, r in enumerate(nets):
        s47_live.append_log(log, {"kind": "ergebnis", "setup": setup, "variant": variant, "signal_hash": f"{setup}{i}",
                                  "trade": {"net_r": r}}, records)


def test_loss_rule_needs_enough_trades_a_clear_loss_and_the_main_rule(tmp_path):
    clear, close = [-1.0, -0.5] * 38, [-1.9, 1.4] * 38
    assert s47_live.rejected(clear[:75]) and s47_live.rejected(clear) and not s47_live.rejected(clear[:74]) and not s47_live.rejected(close)
    log = tmp_path / "journal.jsonl"
    _results(log, "A", clear, variant="V2_WEIT")
    _results(log, "BASE", clear)
    records = s47_live.read_log(log)
    assert s47_live.stop_rejected(log, records, 1) == set()   # variants do not count, the baseline alone never stops


def test_a_stopped_setup_stays_stopped_and_the_baseline_ends_with_the_last_one(tmp_path):
    log = tmp_path / "journal.jsonl"
    _results(log, "A", [-1.0, -0.5] * 38)
    assert s47_live.stop_rejected(log, s47_live.read_log(log), 5) == {"A"}
    _results(log, "A", [300.0])                               # a late winner does not switch it on again
    assert s47_live.stop_rejected(log, s47_live.read_log(log), 6) == {"A"}
    assert [r["trades"] for r in s47_live.read_log(log) if r["kind"] == "abbruch"] == [76]   # written once
    _results(log, "B", [-1.0, -0.5] * 38)
    _results(log, "C", [-1.0, -0.5] * 38)
    assert not s47_live.report(log)["B/HAUPT"]["gestoppt"] and s47_live.report(log)["A/HAUPT"]["gestoppt"]
    assert s47_live.stop_rejected(log, s47_live.read_log(log), 7) == {"A", "B", "C", "BASE"}
    assert all(s47_live.report(log)[f"{s}/HAUPT"]["gestoppt"] for s in ("A", "B", "C", "BASE"))


def test_step_writes_no_signal_for_a_stopped_setup(tmp_path, monkeypatch):
    """Every bar gives a signal in every setup; A has lost enough, so it stays silent in all variants, the others go on."""
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    first = date(2026, 12, 3)
    i = 0
    for d in (first, first + timedelta(days=1), first + timedelta(days=2)):
        for ts, p, q, side in _trades(d):
            i += 1
            rec.add(i, ts, p, q, side == -1)
    rec.save()
    last = json.loads((tmp_path / "state.json").read_text())["last_ms"]
    (tmp_path / "runner.json").write_text(json.dumps({"last_done_end": last - 3_600_000}))
    _results(tmp_path / "journal.jsonl", "A", [-1.0, -0.5] * 38)
    monkeypatch.setattr(s47, "detect", lambda m, setup, k: {"setup": setup, "dir": 1, "end": m.bars[k]["end"]})
    out = s47_live.step(tmp_path, last + 30_000)
    signals = {(r["setup"], r["variant"]) for r in s47_live.read_log(tmp_path / "journal.jsonl") if r["kind"] == "signal"}
    assert out["stopped"] == ["A"]
    assert signals == {(s, v) for s in ("B", "C", "BASE") for v in s47_live.VARIANTS}


def test_two_steps_the_75th_trade_ends_the_setup_in_the_next_step(tmp_path, monkeypatch):
    rec = s47_live.LiveFootprint(tmp_path, fetch=lambda *_: [])
    first = date(2026, 12, 3)
    i = 0
    for d in (first, first + timedelta(days=1), first + timedelta(days=2)):
        for ts, p, q, side in _trades(d):
            i += 1
            rec.add(i, ts, p, q, side == -1)
    rec.save()
    state = json.loads((tmp_path / "state.json").read_text())
    last, log = state["last_ms"], tmp_path / "journal.jsonl"
    cut = last - 3_600_000
    (tmp_path / "runner.json").write_text(json.dumps({"last_done_end": cut - 3_600_000}))
    _results(log, "A", ([-1.0, -0.5] * 38)[:74])
    monkeypatch.setattr(s47, "detect", lambda m, setup, k: {"setup": setup, "dir": 1, "end": m.bars[k]["end"]})
    monkeypatch.setattr(s47, "simulate", lambda *a, **k: {"skip": "test"})

    def signals() -> dict:
        found: dict = {}
        for r in s47_live.read_log(log):
            if r["kind"] == "signal":
                found[r["setup"]] = found.get(r["setup"], 0) + 1
        return found
    (tmp_path / "state.json").write_text(json.dumps({**state, "last_ms": cut}))
    assert s47_live.step(tmp_path, cut + 30_000)["stopped"] == [] and signals()["A"] > 0
    before = signals()
    _results(log, "A", [-1.0])                                # the 75th trade
    (tmp_path / "state.json").write_text(json.dumps(state))
    assert s47_live.step(tmp_path, last + 30_000)["stopped"] == ["A"]
    assert signals()["A"] == before["A"] and signals()["B"] > before["B"]
