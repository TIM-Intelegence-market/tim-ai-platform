"""Paper pause: no journal or shadow is written while the file exists, the chart history goes on."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

import main
from src.dashboard import chart_history, gamma_zones, paper_pause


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
    fetched, candles, journals = _run_journal_loop(monkeypatch)
    assert fetched and candles == fetched
    assert journals == []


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
