"""Earlier gamma levels and zones stay visible in the chart (Uzi 11.12.2026).

"abgelaufene Indikatoren wie z. B. Gamma-Zonen werden nicht nachträglich gezeigt": the chart only drew the gamma
levels and zones standing now. The level log (one line per Deribit snapshot) and the new zone history give every
earlier position, drawn as finished segments where and when they stood.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.dashboard import gamma_data, gamma_zones
from src.dashboard.chart_live import KlineCache, build_live_chart
from src.dashboard.public_en import english_chart_model
from tests.test_chart_live import NOW as CHART_NOW, fake_fetch
from tests.test_gamma_snapshot import _snapshot


def _line(at: datetime, call: float, put: float = 100_000.0, flip: float | None = 105_000.0, symbol: str = "BTCUSDT") -> str:
    return json.dumps({"symbol": symbol, "as_of": at.isoformat(), "call_wall": call, "put_wall": put, "gamma_flip": flip,
                       "max_pain": 110_000.0, "main_expiry": "2026-10-30T08:00:00+00:00",
                       "oi_walls": {"calls": [[120_000.0, 1.0]], "puts": [[95_000.0, 1.0]]}}) + "\n"


def _log(tmp_path: Path, rows: list[tuple[datetime, float]], **kw) -> Path:
    path = tmp_path / "gamma_levels.jsonl"
    path.write_text("".join(_line(at, call, **kw) for at, call in rows))
    return path


def _every_5min(start: datetime, minutes: int, call: float) -> list[tuple[datetime, float]]:
    return [(start + timedelta(minutes=m), call) for m in range(0, minutes, 5)]


def test_a_moved_level_leaves_a_finished_segment_where_it_stood(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    start = CHART_NOW - timedelta(hours=10)
    rows = _every_5min(start, 240, 115_000.0) + _every_5min(start + timedelta(hours=4), 360, 118_000.0)
    path = _log(tmp_path, rows)
    past, open_since = gamma_data.history_drawings(path, "BTCUSDT", 0, CHART_NOW)
    calls = [d for d in past if d["key"] == "call_wall"]
    assert [(d["price"], d["start"], d["end"]) for d in calls] == [(115_000.0, start.isoformat(), (start + timedelta(hours=4)).isoformat())]
    assert calls[0]["label"] == "Opt Call Gamma Wall" and calls[0]["past"] and "Früherer Stand bis" in calls[0]["note"]
    # The stretch still standing is the live line's business; only its start comes back.
    assert {k: v for k, v in open_since["call_wall"].items() if k != "expiry"} == {"since": (start + timedelta(hours=4)).isoformat(), "price": 118_000.0, "brief": 0}
    # Window: segments that ended before the first shown candle are left out.
    assert not [d for d in gamma_data.history_drawings(path, "BTCUSDT", (start + timedelta(hours=5)).timestamp(), CHART_NOW)[0]
                if d["key"] == "call_wall"]
    assert gamma_data.history_drawings(path, "ETHUSDT", 0, CHART_NOW) == ([], {})
    assert gamma_data.history_drawings(None, "BTCUSDT", 0, CHART_NOW) == ([], {})


def test_flicker_between_two_strikes_does_not_cut_the_line(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    start = CHART_NOW - timedelta(hours=6)
    rows = _every_5min(start, 120, 115_000.0)
    rows[10] = (rows[10][0], 116_000.0)   # one snapshot elsewhere, then back: noise, not a move
    rows[11] = (rows[11][0], 116_000.0)
    path = _log(tmp_path, rows)
    runs = gamma_data._level_runs(gamma_data._read_log(path)["BTCUSDT"], "call_wall")
    assert len(runs) == 1 and runs[0]["open"] and runs[0]["start"] == start.timestamp()


def test_a_gap_ends_the_segment_and_a_stale_log_finishes_the_last_one(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    start = CHART_NOW - timedelta(hours=8)
    rows = _every_5min(start, 60, 115_000.0) + _every_5min(start + timedelta(hours=3), 60, 115_000.0)
    path = _log(tmp_path, rows)
    past, open_since = gamma_data.history_drawings(path, "BTCUSDT", 0, CHART_NOW)
    calls = [d for d in past if d["key"] == "call_wall"]
    # Runtime off between the two hours: two pieces, the second finished because the log stopped 4 h ago.
    assert len(calls) == 2 and "call_wall" not in open_since
    assert calls[0]["end"] == (start + timedelta(minutes=55, seconds=gamma_data.REFRESH_SECONDS)).isoformat()


def test_the_log_is_read_incrementally(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    start = CHART_NOW - timedelta(hours=2)
    path = _log(tmp_path, _every_5min(start, 30, 115_000.0))
    assert len(gamma_data._read_log(path)["BTCUSDT"]) == 6
    with path.open("a") as handle:
        handle.write(_line(start + timedelta(minutes=30), 115_000.0) + '{"symbol": "BTCUSDT", "as_of": "2026-')  # half a line
    assert len(gamma_data._read_log(path)["BTCUSDT"]) == 7
    with path.open("a") as handle:
        handle.write('10-26T21:00:00+00:00", "call_wall": 1.0}\n')
    assert len(gamma_data._read_log(path)["BTCUSDT"]) == 8


def test_chart_shows_past_levels_and_the_full_age_of_the_current_one(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    snap = _snapshot(as_of=CHART_NOW - timedelta(minutes=3))
    current = next(level for level in snap["levels"] if level["key"] == "call_wall")["price"]
    start = CHART_NOW - timedelta(hours=20)
    rows = _every_5min(start, 360, current * 0.9) + _every_5min(start + timedelta(hours=6), 14 * 60 - 3, current)
    path = _log(tmp_path, rows)
    model = build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW,
                             gamma={"BTCUSDT": snap}, gamma_log=path)
    walls = [d for d in model["drawings"] if d["group"] == "gamma" and d["name"] == "Call Gamma Wall"]
    past = [d for d in walls if d.get("past")]
    live = [d for d in walls if not d.get("past")]
    assert len(past) == 1 and past[0]["price"] == current * 0.9 and past[0]["t2"] < model["candles"][-1]["time"]
    # The live wall reaches back to when the level log first saw it there, not just to this snapshot.
    assert len(live) == 1 and live[0]["start"] == (start + timedelta(hours=6)).isoformat() and live[0]["bars"] > 20
    public = english_chart_model(model)
    note = next(d["note"] for d in public["drawings"] if d.get("past") and d["group"] == "gamma")
    assert note.startswith("Earlier position, stood here until ") and "Deribit" in note


def _zone_view(level: float = 99_000.0, status: str = "OK") -> dict:
    zone = {"key": "put_wall", "name": "Put Wall", "level": level, "low": level, "high": level + 200, "side": "bid", "wall_qty": 300.0}
    return {"status": status, "zones": [zone] if status == "OK" else []}


def test_zone_history_writes_on_change_and_heartbeat_and_draws_earlier_zones(tmp_path) -> None:
    gamma_zones._HISTORY_LAST.clear()
    gamma_zones._HISTORY_CACHE.clear()
    path = tmp_path / "zones.jsonl"
    t0 = datetime(2027, 1, 15, 8, tzinfo=timezone.utc)
    for minute in range(0, 120, 1):   # same zone for two hours, a refresh every minute
        gamma_zones.record_history(path, "BTCUSDT", _zone_view(), t0 + timedelta(minutes=minute))
    assert len(path.read_text().splitlines()) == 8   # once at the start and every 15 min, not 120 lines
    gamma_zones.record_history(path, "BTCUSDT", _zone_view(98_000.0), t0 + timedelta(minutes=120))
    for minute in range(121, 180):
        gamma_zones.record_history(path, "BTCUSDT", _zone_view(98_000.0), t0 + timedelta(minutes=minute))
    now = t0 + timedelta(minutes=180)
    drawings = gamma_zones.history_drawings(path, "BTCUSDT", 0, now)
    (earlier,) = drawings   # the zone still shown at the newest line is the live drawing's business
    assert earlier["band"] == [99_000.0, 99_200.0] and earlier["past"] and earlier["group"] == "gamma_ob"
    assert earlier["start"] == t0.isoformat() and earlier["end"] == (t0 + timedelta(minutes=120)).isoformat()
    assert "Kaufmauer" in earlier["note"]
    assert english_chart_model({"drawings": [earlier]})["drawings"][0]["note"].startswith("Earlier zone, stood here until ")
    # Runtime off for hours: the newest zone is finished at the last line, not drawn to now.
    later = gamma_zones.history_drawings(path, "BTCUSDT", 0, now + timedelta(hours=3))
    assert [d["band"][0] for d in later] == [99_000.0, 98_000.0]
    assert later[1]["end"] == (t0 + timedelta(minutes=165)).isoformat()


def test_an_invalid_view_ends_zones_without_inventing_them(tmp_path) -> None:
    gamma_zones._HISTORY_LAST.clear()
    gamma_zones._HISTORY_CACHE.clear()
    path = tmp_path / "zones.jsonl"
    t0 = datetime(2027, 1, 15, 8, tzinfo=timezone.utc)
    gamma_zones.record_history(path, "BTCUSDT", _zone_view(), t0)
    gamma_zones.record_history(path, "BTCUSDT", _zone_view(status="STALE"), t0 + timedelta(minutes=10))
    (zone,) = gamma_zones.history_drawings(path, "BTCUSDT", 0, t0 + timedelta(minutes=20))
    assert zone["end"] == (t0 + timedelta(minutes=10)).isoformat()
    assert gamma_zones.history_drawings(path, "BTCUSDT", (t0 + timedelta(hours=1)).timestamp(), t0 + timedelta(minutes=40)) == []


def test_chart_draws_earlier_zone_as_band_that_ends(tmp_path) -> None:
    gamma_zones._HISTORY_LAST.clear()
    gamma_zones._HISTORY_CACHE.clear()
    path = tmp_path / "zones.jsonl"
    t0 = CHART_NOW - timedelta(hours=10)
    gamma_zones.record_history(path, "BTCUSDT", _zone_view(112_000.0), t0)
    for quarter in range(1, 13):   # three hours, a line every 15 min
        gamma_zones.record_history(path, "BTCUSDT", _zone_view(112_000.0), t0 + timedelta(minutes=15 * quarter))
    gamma_zones.record_history(path, "BTCUSDT", _zone_view(status="STALE"), t0 + timedelta(hours=3))
    model = build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma_zone_history=path)
    (band,) = [d for d in model["drawings"] if d["group"] == "gamma_ob"]
    assert band["past"] and band["band"] == [112_000.0, 112_200.0] and band["bars"] == 6
