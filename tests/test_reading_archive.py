"""TIM analysis log (Uzi 07.12.2026): one reading per closed candle and timeframe, kept on /analyses (login)."""

from __future__ import annotations

import json
from datetime import timedelta

from src.dashboard import public_en
from src.dashboard.reading_archive import ReadingArchive, ReadingRecorder, closed_candles, load
from tests.test_chart_reading import NOW, _model, _pump_then_sell


def _btc():
    prices, deltas = _pump_then_sell()
    return _model(prices, deltas, levels=(("day", "1D VAL", 62400.0), ("day", "1D VAH", 63400.0)))


def test_forming_candle_is_left_out():
    model = _btc()
    assert len(closed_candles(model, "30m", NOW)) == 24  # the last bar closed exactly at NOW
    assert len(closed_candles(model, "30m", NOW - timedelta(minutes=1))) == 23
    assert closed_candles(model, "1h", NOW)[-1]["time"] + 3600 <= NOW.timestamp()


def test_one_entry_per_closed_candle_in_both_languages(tmp_path):
    archive = ReadingArchive(tmp_path)
    entry = archive.record(_btc(), "30m", NOW)
    assert entry and entry["timeframe"] == "30m" and entry["closed_at"].startswith("2026-11-23T16:30")
    assert entry["text"]["en"]["sentences"] and entry["text"]["de"]["sentences"]
    assert "Sellers in control" in " ".join(s["text"] for s in entry["text"]["en"]["sentences"])
    assert "Verkäufer führen" in " ".join(s["text"] for s in entry["text"]["de"]["sentences"])
    # Same candle again (next check a minute later, or after a restart): nothing new.
    assert archive.record(_btc(), "30m", NOW + timedelta(minutes=1)) is None
    assert ReadingArchive(tmp_path).record(_btc(), "30m", NOW + timedelta(minutes=5)) is None
    assert len(load(tmp_path, "30m")) == 1


def test_new_candle_is_appended_newest_first_and_old_ones_trimmed(tmp_path):
    archive = ReadingArchive(tmp_path, max_entries=3)
    model = _btc()
    for i in range(6):
        shifted = {**model, "candles": [{**c, "time": c["time"] + i * 1800} for c in model["candles"]]}
        assert archive.record(shifted, "30m", NOW + timedelta(minutes=30 * i))
    entries = load(tmp_path, "30m")
    assert 3 <= len(entries) <= 4  # trimmed back to max_entries once it grows past it
    assert entries[0]["candle_time"] > entries[-1]["candle_time"]


def test_broken_line_is_skipped_and_too_few_candles_write_nothing(tmp_path):
    (tmp_path / "btc_1h.jsonl").write_text("not json\n" + json.dumps({"schema": "other"}) + "\n", encoding="utf-8")
    assert load(tmp_path, "1h") == []
    short = {**_btc(), "candles": _btc()["candles"][:4]}
    assert ReadingArchive(tmp_path).record(short, "1h", NOW) is None


def test_recorder_keeps_going_when_one_timeframe_fails(tmp_path):
    def build(tf):
        if tf == "1w":
            raise RuntimeError("exchange down")
        return {**_btc(), "timeframe": tf}

    written = ReadingRecorder(build, ReadingArchive(tmp_path)).tick(NOW)
    # The test bars are 30m apart, so on 1d too few of them count as closed; 1w failed, the rest were written.
    assert {e["timeframe"] for e in written} == {"30m", "1h", "4h"}
    assert load(tmp_path, "1w") == []


def test_page_shows_newest_per_timeframe_and_the_log(tmp_path):
    archive = ReadingArchive(tmp_path)
    entry = archive.record(_btc(), "30m", NOW)
    entries = {"30m": [entry], "1h": [], "4h": [], "1d": [], "1w": []}
    html = public_en.archive_page(entries, "30m", "de")
    assert "TIM-Analyse-Protokoll" in html and "Neueste Analyse je Zeitrahmen" in html and "Protokoll BTC 30m" in html
    assert "23.11.2026 17:30" in html  # 16:30 UTC = 17:30 German time
    assert html.count("Noch keine Analyse.") == 4 and "<script" not in html
    english = public_en.archive_page(entries, "evil<", "en")
    assert "TIM analysis log" in english and "evil<" not in english


def test_recorder_builds_a_chart_only_when_a_new_candle_can_have_closed(tmp_path):
    built = []

    def build(tf):
        built.append(tf)
        return {**_btc(), "timeframe": tf}

    recorder = ReadingRecorder(build, ReadingArchive(tmp_path))
    recorder.tick(NOW)
    first = list(built)
    built.clear()
    recorder.tick(NOW + timedelta(minutes=1))  # nothing new closed on the logged timeframes
    assert set(built) == set(first) - {"30m", "1h", "4h"}  # 1d/1w had too few test bars, still unknown: tried again
    built.clear()
    recorder.tick(NOW + timedelta(minutes=30))  # a new 30m candle can have closed
    assert "30m" in built and "4h" not in built


def test_weeks_start_on_monday():
    from datetime import datetime, timezone

    archive = ReadingArchive.__new__(ReadingArchive)
    archive.last = {"1w": int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp())}  # a Monday
    recorder = ReadingRecorder(lambda tf: {}, archive)
    assert recorder.up_to_date("1w", datetime(2026, 12, 10, 12, tzinfo=timezone.utc))
    assert not recorder.up_to_date("1w", datetime(2026, 12, 14, 0, 1, tzinfo=timezone.utc))
