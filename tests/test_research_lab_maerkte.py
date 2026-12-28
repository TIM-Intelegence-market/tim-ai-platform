"""US stocks and gold next to crypto: recording, back-filling, correlation and its wording on the market read."""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from src.dashboard import maerkte_view
from src.research_lab.kontext import maerkte as mk

NOW = datetime(2026, 12, 28, 13, 7, 30, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def _price(symbol: str, t: int) -> float:
    """QQQ moves like BTC, gold exactly against it, SPY on its own rhythm."""
    h = t / mk.HOUR
    wave = math.sin(h * 1.7) + math.sin(h * 0.37)
    if symbol == "XAUUSDT":
        wave = -wave
    if symbol == "SPYUSDT":
        wave = math.sin(h * 2.9 + 1)
    return 100 * math.exp(0.01 * wave)


def _exchange(calls: list[str] | None = None, broken: str = ""):
    def fetch(url: str):
        symbol, start, end = re.search(r"symbol=(\w+)&.*startTime=(\d+)&endTime=(\d+)", url).groups()
        if calls is not None:
            calls.append(f"{symbol} {datetime.fromtimestamp(int(start) / 1000, timezone.utc).date()}")
        if symbol == broken:
            raise OSError("down")
        out = []
        for t in range(int(start), min(int(end), NOW_MS) + 1, mk.MINUTE):
            p = str(_price(symbol, t + mk.MINUTE))
            out.append([t, p, p, p, p, "2", t + mk.MINUTE - 1, "200", 7, "1", "90", "0"])
        return out
    return fetch


def _update(root, **kw):
    return mk.update(root, NOW_MS, kw.pop("fetch", _exchange()), sleep=lambda s: None, **kw)


def test_newest_days_first_limited_and_finished_days_are_not_asked_again(tmp_path, monkeypatch):
    monkeypatch.setattr(mk, "START", date(2026, 12, 26))
    calls: list[str] = []
    first = _update(tmp_path, fetch=_exchange(calls), max_calls=8)
    assert calls[0] == "BTCUSDT 2026-12-28" and calls[6] == "BTCUSDT 2026-12-27"
    assert first == {"calls": 8, "failed": 0, "short_days": 0, "missing_days": 10}
    calls.clear()
    assert _update(tmp_path, fetch=_exchange(calls))["missing_days"] == 0
    assert "BTCUSDT 2026-12-28" in calls and "BTCUSDT 2026-12-27" not in calls
    assert len(mk.read_day(tmp_path, "XAUUSDT", date(2026, 12, 26))) == 1440


def test_the_running_minute_is_left_out_and_the_open_day_becomes_final(tmp_path, monkeypatch):
    monkeypatch.setattr(mk, "START", date(2026, 12, 28))
    _update(tmp_path)
    assert mk.read_day(tmp_path, "BTCUSDT", date(2026, 12, 28))[-1][0] == NOW_MS // mk.MINUTE * mk.MINUTE - mk.MINUTE
    folder = tmp_path / "maerkte" / "BTCUSDT"
    assert [p.name for p in folder.iterdir()] == ["2026-12-28.offen.jsonl.gz"]
    later = NOW_MS + mk.DAY
    monkeypatch.setitem(globals(), "NOW_MS", later)
    mk.update(tmp_path, later, _exchange(), sleep=lambda s: None)
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12-28.jsonl.gz", "2026-12-29.offen.jsonl.gz"]


def test_a_failing_symbol_and_odd_candles_do_not_stop_or_spoil_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(mk, "START", date(2026, 12, 28))
    assert _update(tmp_path, fetch=_exchange(broken="SPYUSDT"))["failed"] == 1
    assert mk.read_day(tmp_path, "SPYUSDT", date(2026, 12, 28)) == [] and mk.read_day(tmp_path, "XAUUSDT", date(2026, 12, 28))
    start = mk._ms(date(2026, 12, 28))
    odd = [[start, "10", "9", "8", "10", "1", start + 59_999, "1", 1, "1", "1", "0"]]  # high below the open
    with pytest.raises(ValueError):
        mk.fetch_day("BTCUSDT", date(2026, 12, 28), NOW_MS, lambda url: odd)


def test_correlation_row_and_missing_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(mk, "START", NOW.date() - timedelta(days=8))
    counts = mk.run_once(tmp_path, NOW_MS, _exchange(), lambda s: None)
    assert counts["failed"] == 0
    row = json.loads((tmp_path / "maerkte/zusammenhang/2026-12-28.jsonl").read_text())
    assert row["stunde"] == "2026-12-28T13:00:00+00:00"
    btc = row["zusammenhang"]["BTCUSDT"]
    assert btc["nasdaq"]["7t"] == 1.0 and btc["gold"]["7t"] == -1.0 and abs(btc["sp500"]["7t"]) < 0.5
    assert btc["nasdaq"]["30t"] is None  # only eight days are there: no number instead of a guess
    hour = NOW_MS // mk.HOUR * mk.HOUR
    want = (_price("QQQUSDT", hour) / _price("QQQUSDT", hour - mk.DAY) - 1) * 100
    assert row["kurse"]["QQQUSDT"]["aenderung_24h"] == pytest.approx(want, abs=1e-3)


def _row(**kw):
    link = {"nasdaq": {"30t": 0.45}, "sp500": {"30t": 0.42}, "gold": {"30t": 0.13}}
    return {"stunde": "2026-12-28T13:00:00+00:00", "zusammenhang": {"BTCUSDT": link},
            "kurse": {s: {"aenderung_24h": v} for s, v in (("QQQUSDT", 0.4), ("SPYUSDT", 0.2), ("XAUUSDT", -1.3))}, **kw}


def test_wording_in_both_languages():
    de = maerkte_view.text("de", _row())
    assert de.startswith("Nasdaq +0,4 %, S&P 500 +0,2 %, Gold −1,3 % in 24 h.")
    assert "deutlich mit Nasdaq (0,45)" in de and "unabhängig von Gold (0,13)" in de and "kein Signal" in de
    en = maerkte_view.text("en", _row())
    assert "Gold −1.3% in 24h." in en and "clearly with Nasdaq (0.45)" in en and "independently of gold (0.13)" in en


def test_no_fresh_row_means_no_line(tmp_path):
    assert maerkte_view.load(tmp_path, NOW.timestamp()) is None
    (tmp_path / "2026-12-28.jsonl").write_text(json.dumps(_row()) + "\n")
    assert maerkte_view.load(tmp_path, NOW.timestamp())["stunde"].startswith("2026-12-28T13")
    assert maerkte_view.load(tmp_path, NOW.timestamp() + 4 * 3600) is None
    assert maerkte_view.text("de", {"kurse": {}}) == ""
