"""Paper pause: no journal or shadow is written while the file exists, the chart history goes on."""
import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from src.dashboard import chart_history, chart_live, gamma_zones, lagebild, level_overview, move_context, paper_pause


class _Reached(Exception):
    pass


def _app(state):
    app = object.__new__(main.TIMApplication)
    app.worker_stop = asyncio.Event()
    app.dashboard_state = state
    app.repository = None
    return app


@pytest.fixture
def pause_file(tmp_path, monkeypatch):
    path = tmp_path / "PAPIER_AUS"
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", path)
    return path


def _run_journal_loop(monkeypatch):
    fetched, candles, journals = [], [], []

    def chart_series():
        journals.append(1)
        raise _Reached

    state = SimpleNamespace(lock=threading.RLock(), record_chart_candle=candles.append, chart_series=chart_series)
    monkeypatch.setattr(chart_history, "fetch_history", lambda symbol, tf: fetched.append(tf) or [tf])
    monkeypatch.setattr(main, "PLAN_JOURNAL_INTERVAL_SECONDS", 0.01)

    async def go():
        app = _app(state)
        task = asyncio.create_task(app._plan_journal_loop())
        await asyncio.sleep(0.3)
        app.worker_stop.set()
        try:
            await asyncio.wait_for(task, 5)
        except _Reached:
            pass

    asyncio.run(go())
    return fetched, candles, journals


def test_pause_keeps_chart_history_but_skips_journals(pause_file, monkeypatch):
    pause_file.touch()
    analysed = []
    monkeypatch.setattr(paper_pause, "keep_analysis", analysed.append)
    fetched, candles, journals = _run_journal_loop(monkeypatch)
    assert fetched and candles == fetched
    assert journals == [] and analysed


def test_without_file_the_journals_run(pause_file, monkeypatch):
    _, _, journals = _run_journal_loop(monkeypatch)
    assert journals == [1]


@pytest.mark.parametrize("paused, expected", [(True, 0), (False, 1)])
def test_gamma_zone_log_rests_while_the_view_goes_on(pause_file, monkeypatch, paused, expected):
    if paused:
        pause_file.touch()
    seen, written = [], []
    status = next(iter(gamma_zones.WATCH_STATUSES))
    monkeypatch.setattr(gamma_zones, "refresh", lambda *a: seen.append(1) or {"status": status, "mid": 1.0})
    monkeypatch.setattr(gamma_zones, "update", lambda *a: written.append(1))

    async def go():
        app = _app(SimpleNamespace(gamma_zone_watch_path="x"))
        task = asyncio.create_task(app._gamma_zones_loop())
        await asyncio.sleep(0.2)
        app.worker_stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    assert seen == [1] and len(written) == expected


def test_market_picture_goes_on_without_touching_trades(tmp_path):
    path = tmp_path / "tim_lagebild.json"
    trades = [{"status": "OFFEN", "richtung": "SHORT", "einstieg": 100.0}]
    path.write_text(json.dumps({**lagebild._leer(), "trades": trades}), encoding="utf-8")
    view = {"as_of": "2026-12-22T11:00:00+00:00", "price": 100.0, "all": []}
    trend = {"tag": {"richtung": "AB"}, "h4": {"richtung": "AB"}}
    for unknown in (None, {**trend, "h4": {"richtung": "UNBEKANNT"}}):  # missing candles are no "neutral" verdict
        lagebild.nur_bild(path, view, unknown)
        stand = lagebild.laden(path)
        assert stand["bilder"] == [] and stand["lage_unbekannt"] is True
    assert lagebild.nur_bild(path, view, unknown) is False  # nothing new to write
    assert lagebild.nur_bild(path, view, trend) is True
    from src.dashboard import ai_trades
    assert ai_trades._now(lagebild.laden(path)) == "SHORT"
    lagebild.nur_bild(path, view, None)  # trend lost again: the old picture is not "now"
    assert ai_trades._now(lagebild.laden(path)) is None and len(lagebild.laden(path)["bilder"]) == 1
    assert lagebild.nur_bild(path, view, trend) is True and ai_trades._now(lagebild.laden(path)) == "SHORT"
    lagebild.nur_bild(path, {**view, "price_stale": True}, trend)  # the price feed stands still: old candles are no verdict of now
    assert ai_trades._now(lagebild.laden(path)) is None and len(lagebild.laden(path)["bilder"]) == 1
    assert lagebild.nur_bild(path, view, trend) is True
    assert lagebild.nur_bild(path, view, trend) is False  # unchanged picture is not written again
    stand = lagebild.laden(path)
    assert stand["trades"] == trades and len(stand["bilder"]) == 1


def test_analysis_updates_moves_and_picture_and_survives_a_failure(monkeypatch):
    calls = []
    state = SimpleNamespace(lock=threading.RLock(), chart_series=dict, orderflow_live=None, footprint=None)

    def broken(*args):
        raise RuntimeError

    monkeypatch.setattr(move_context, "sources_from_state", lambda state: {})
    monkeypatch.setattr(move_context, "update", broken)
    monkeypatch.setattr(level_overview, "build", lambda *args: {"as_of": "x"})
    monkeypatch.setattr(level_overview, "_trend", lambda *args: None)
    monkeypatch.setattr(lagebild, "nur_bild", lambda *args: calls.append(args[1]))
    paper_pause.keep_analysis(state)
    assert calls == [{"as_of": "x"}]


def test_chart_hides_unfollowed_trades_and_shows_the_current_picture(tmp_path, pause_file) -> None:
    """Uzi 24.12.2026: the short of 22.12. stayed on the chart although nobody followed it to its stop any more."""
    def trade(name, status):
        return {"id": name, "richtung": "SHORT", "einstieg": 45373.88, "stop": 45963.05, "eroeffnet": "2026-12-22T05:23:44Z",
                "laeufer": {"status": status, "ziel_1_preis": 44490.13, "ziel_rest": 42525.0,
                            "geschlossen": "2026-12-22T09:00:00Z" if status == "GESCHLOSSEN" else None}}

    path = tmp_path / "tim_lagebild.json"
    state = {"trades": [trade("open", "OFFEN"), trade("done", "GESCHLOSSEN")],
             "bilder": [{"zeit": "2026-12-22T05:00:00Z", "lage": "SHORT"}, {"zeit": "2026-12-24T15:00:00Z", "lage": "NEUTRAL"}]}
    path.write_text(json.dumps(state), encoding="utf-8")
    before, paths = path.read_bytes(), {"lagebild": path}
    now = datetime(2026, 12, 24, 15, 5, tzinfo=timezone.utc)

    assert [e["id"] for e in chart_live.load_plan_journals(paths)["lagebild"]] == ["open", "done"]
    assert chart_live.market_picture(paths, now) is None  # without a pause the open trade itself is on the chart

    pause_file.touch()
    assert [e["id"] for e in chart_live.load_plan_journals(paths)["lagebild"]] == ["done"]
    assert chart_live.market_picture(paths, now) == {"market": "BTC", "side": "NEUTRAL", "as_of": "2026-12-24T15:00:00Z",
                                                     "when": "24.12. 16:00"}
    assert chart_live.market_picture(paths, now + timedelta(hours=3)) is None  # an old picture is not "now"
    assert chart_live.market_picture(paths, now - timedelta(minutes=5, seconds=30)) is None  # nor is one from the future
    assert path.read_bytes() == before
    path.write_text(json.dumps({**state, "lage_unbekannt": True}), encoding="utf-8")
    assert chart_live.market_picture(paths, now) is None
    path.write_text("{broken", encoding="utf-8")
    assert chart_live.market_picture(paths, now) is None and chart_live.market_picture({}, now) is None


def test_chart_label_of_market_picture_names_method_market_time_and_not_tims_stand(tmp_path, pause_file) -> None:
    """B1 (27.12.2026): the mark on the chart says whose reading it is and when it was made."""
    path = tmp_path / "tim_lagebild.json"
    path.write_text(json.dumps({"trades": [], "bilder": [{"zeit": "2026-12-24T15:00:00Z", "lage": "LONG"}]}), encoding="utf-8")
    pause_file.touch()
    now = datetime(2026, 12, 24, 15, 5, tzinfo=timezone.utc)

    picture = chart_live.market_picture({"lagebild": path}, now)
    assert picture == {"market": "BTC", "side": "LONG", "as_of": "2026-12-24T15:00:00Z", "when": "24.12. 16:00"}

    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    for text in ("Market picture", "Lagebild", "trend from day EMA20 + 4h EMA50",
                 "Trend aus Tag EMA20 + 4h EMA50", "not TIM's stand", "nicht TIMs Stand",
                 "picture.when", "Berlin", "`${PT.now} · ${picture.market || 'BTC'} · ${PT.sides[picture.side]}`",
                 "`${PT.standAt} ${when} Berlin`", "`${PT.untested} · ${PT.notStand}`",
                 "mediaSize.height - (15 * lines.length + 3)"):
        assert text in script, text
    assert "`${PT.now}: ${PT.sides[picture.side]} (${PT.untested})`" not in script
    assert "`${PT.now} (${PT.own}) · ${picture.market || 'BTC'}\\n`" not in script
