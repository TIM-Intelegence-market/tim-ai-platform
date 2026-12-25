"""Faster chart (25.12.2026): same data, but candles loaded side by side, one build per answer, short reuse, packed JSON."""
from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from src.dashboard import chart_live, footprint_data, plan_journal
from src.dashboard.server import DashboardServer
from src.dashboard.state import DashboardState
from src.dashboard.ttl_cache import GZIP_MIN_BYTES, TTLCache, gzip_json


def test_ttl_cache_builds_once_for_parallel_requests_and_drops_old_answers() -> None:
    now, built = [100.0], []
    cache = TTLCache(clock=lambda: now[0])

    def build() -> str:
        built.append(1)
        time.sleep(0.05)
        return "answer"

    threads = [threading.Thread(target=cache.get, args=("chart", 4.0, build)) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(built) == 1
    now[0] += 4.0
    assert cache.get("other", 4.0, lambda: "x") == "x"
    assert list(cache.items) == ["other"]  # the expired chart is not kept in memory
    cache.get("chart", 4.0, build)
    assert len(built) == 2


def test_ttl_cache_does_not_keep_a_failed_build() -> None:
    cache = TTLCache()
    with pytest.raises(ValueError):
        cache.get("chart", 4.0, lambda: (_ for _ in ()).throw(ValueError()))
    assert cache.get("chart", 4.0, lambda: "ok") == "ok"


def test_gzip_only_for_large_json_and_clients_that_take_it() -> None:
    payload = b'{"a": "' + b"x" * GZIP_MIN_BYTES + b'"}'
    packed = gzip_json(payload, "application/json", "br, gzip;q=0.8")
    assert packed is not None and gzip.decompress(packed) == payload
    assert gzip_json(payload, "application/json", None) is None
    assert gzip_json(payload, "application/json", "gzip;q=0") is None
    assert gzip_json(payload, "text/html; charset=utf-8", "gzip") is None  # pages can carry a form token
    assert gzip_json(b"{}", "application/json", "gzip") is None


def _rows(symbol: str, interval: str, limit: int) -> list[dict]:
    return [{"symbol": symbol, "interval": interval, "limit": limit}]


def test_prefetch_loads_the_missing_candles_side_by_side_and_only_once(monkeypatch) -> None:
    asked, running, peak, lock = [], [0], [0], threading.Lock()

    def fetch(market: str):
        def run(symbol: str, interval: str, limit: int) -> list[dict]:
            with lock:
                asked.append((market, interval, limit))
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return _rows(symbol, interval, limit)
        return run

    monkeypatch.setattr(chart_live, "CACHE", chart_live.KlineCache(fetch("spot")))
    monkeypatch.setattr(chart_live, "PERP_CACHE", chart_live.KlineCache(fetch("perp")))
    trades = {"symbol": "BTCUSDT", "days": {"2026-12-25": [[0, 1.0, 1.0, 1.0]]}}
    args = ("BTCUSDT", ("15m", "30m", "4h"), "perp", {}, trades, trades)
    chart_live.prefetch_candles(*args)
    assert len(asked) == len(set(asked)) and 1 < peak[0] <= chart_live.PREFETCH_WORKERS
    assert {("perp", "15m", chart_live.VIEW_LIMIT), ("spot", "15m", 2), ("spot", "4h", chart_live.VIEW_LIMIT)} <= set(asked)
    before = len(asked)
    chart_live.prefetch_candles(*args)
    assert len(asked) == before
    asked.clear()
    chart_live.prefetch_candles("NDX", ("15m",), None)
    chart_live.prefetch_candles("USDTD", ("15m",), None)
    assert asked == []


@pytest.mark.parametrize("market", ["spot", "perp"])
@pytest.mark.parametrize("runtime", [False, True])
def test_prefetch_asks_for_exactly_what_the_chart_reads(monkeypatch, market: str, runtime: bool) -> None:
    """If a build reads other candles one day, this test says so (the page would only get slower, not wrong)."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)

    def candles(symbol: str, interval: str, limit: int) -> list[dict]:
        step = timedelta(seconds=chart_live.INTERVAL_SECONDS[interval])
        start = datetime.fromtimestamp(now.timestamp() // step.total_seconds() * step.total_seconds(), timezone.utc) - (limit - 1) * step
        return [{"symbol": symbol, "timeframe": interval, "open_time": (start + i * step).isoformat(),
                 "close_time": (start + (i + 1) * step).isoformat(), "open": 100.0, "high": 101.0 + i % 7, "low": 99.0 - i % 5,
                 "close": 100.0 + i % 3, "volume": 1.0, "closed": i < limit - 1, "provenance": "t"} for i in range(min(limit, 120))]

    asked: list[tuple] = []

    def cache(name: str):
        return chart_live.KlineCache(lambda s, i, n: (asked.append((name, i, n)), candles(s, i, n))[1])

    series = {tf: candles("BTCUSDT", tf, 60)[:-1] for tf in chart_live.LEVEL_TIMEFRAMES[:4]} if runtime else {}
    bucket = int(now.timestamp()) // 300 * 300 - 600
    trades = {"symbol": "BTCUSDT", "tick": 1.0, "bucket_seconds": 300, "source": "t", "updated_at": now.isoformat(), "bubbles": {},
              "days": {datetime.fromtimestamp(bucket, timezone.utc).date().isoformat(): [[bucket, 100.0, 1.0, 2.0]]}, "complete": {}}

    def run(work) -> set[tuple]:
        asked.clear()
        monkeypatch.setattr(chart_live, "CACHE", cache("spot"))
        monkeypatch.setattr(chart_live, "PERP_CACHE", cache("perp"))
        work()
        return set(asked)

    frames = ("15m", "30m", "4h")
    read = run(lambda: [chart_live.build_live_chart("BTCUSDT", tf, series, footprint=trades, perp=trades, market=market,
                                                    liquidation_root=False, macro=[]) for tf in frames])
    loaded = run(lambda: chart_live.prefetch_candles("BTCUSDT", frames, market, series, trades, trades))
    assert loaded == read


def test_journals_are_read_again_only_after_a_change(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "journal.json"

    def write(ids: list[str]) -> None:
        plan_journal.save({**plan_journal.empty_journal(), "entries": [{"id": i, "status": "CLOSED"} for i in ids]}, path)

    reads = []
    original = plan_journal.load_view
    monkeypatch.setattr(plan_journal, "load_view", lambda p: (reads.append(p), original(p))[1])
    key = next(k for k in chart_live.PLAN_JOURNALS if k not in chart_live.PLAIN_JOURNALS)
    write(["a"])
    first = chart_live.load_plan_journals({key: path})
    first[key].append({"id": "caller"})  # a caller's list is its own
    assert [e["id"] for e in chart_live.load_plan_journals({key: path})[key]] == ["a"]
    assert len(reads) == 1
    write(["a", "b"])
    assert [e["id"] for e in chart_live.load_plan_journals({key: path})[key]] == ["a", "b"]
    # A log that breaks next to an unchanged view locks the journal at once, as before.
    plan_journal.events_path_for(path).write_text("not an event\nnor this\n", encoding="utf-8")
    assert chart_live.load_plan_journals({key: path})[key] == []
    path.unlink()
    plan_journal.events_path_for(path).unlink()
    assert chart_live.load_plan_journals({key: path})[key] == []


def test_an_edited_log_of_the_same_size_locks_the_journal(tmp_path: Path) -> None:
    from src.dashboard import journal_log

    path = tmp_path / "journal.json"
    events = plan_journal.events_path_for(path)
    journal_log.append(events, [{"event_id": "1", "kind": "TEST", "note": "aaaa"}])
    plan_journal.save({**plan_journal.empty_journal(), "entries": [{"id": "a", "status": "CLOSED"}]}, path)
    key = next(k for k in chart_live.PLAN_JOURNALS if k not in chart_live.PLAIN_JOURNALS)
    known = plan_journal.load_view(path).get("entries") or []
    assert chart_live.load_plan_journals({key: path})[key] == known
    events.write_bytes(events.read_bytes().replace(b"aaaa", b"bbbb"))
    assert str(plan_journal.load_view(path).get("integrity")).startswith("LOG_BROKEN")
    assert chart_live.load_plan_journals({key: path})[key] == []


def test_day_profile_is_computed_once_per_rows_list(monkeypatch) -> None:
    calls = []
    original = footprint_data.profile_from_rows
    monkeypatch.setattr(footprint_data, "profile_from_rows", lambda *a: (calls.append(1), original(*a))[1])
    rows = [[0, 100.0, 1.0, 2.0], [0, 101.0, 3.0, 1.0]]
    store = {"symbol": "SPEEDTEST", "source": "t", "tick": 1.0, "days": {"2026-12-24": rows}}
    first = footprint_data._day_profile(store, "2026-12-24", 60)
    first["rows"][0]["bid"] = -1  # a caller's copy is its own
    second = footprint_data._day_profile(store, "2026-12-24", 60)
    assert len(calls) == 1 and second == original(rows, 1.0, 60)
    store["days"] = {"2026-12-24": rows + [[0, 102.0, 9.0, 9.0]]}
    assert footprint_data._day_profile(store, "2026-12-24", 60) == original(store["days"]["2026-12-24"], 1.0, 60)
    assert len(calls) == 2
    store["days"] = {"2026-12-25": rows}  # the old day left the store: its rows are not kept in memory
    footprint_data._day_profile(store, "2026-12-25", 60)
    assert [list(days) for slot, days in footprint_data._PROFILES.items() if "SPEEDTEST" in slot] == [["2026-12-25"]]


def test_a_failure_next_to_a_success_keeps_the_pause(monkeypatch) -> None:
    asked = []

    def fetch(symbol: str, interval: str, limit: int) -> list[dict]:
        asked.append(interval)
        if interval == "15m":
            raise TimeoutError
        time.sleep(0.05)  # answers after the failure
        return _rows(symbol, interval, limit)

    cache = chart_live.KlineCache(fetch)
    monkeypatch.setattr(chart_live, "CACHE", cache)
    monkeypatch.setattr(chart_live, "PERP_CACHE", chart_live.KlineCache(fetch))
    chart_live.prefetch_candles("ETHUSDT", ("15m",), None)
    assert asked.count("15m") == 1 and cache.failed_at is not None
    asked.clear()
    assert cache.get("ETHUSDT", "15m", chart_live.VIEW_LIMIT)[1] is not None  # no second wait for the same timeout
    cache.rows.clear()
    chart_live.prefetch_candles("ETHUSDT", ("15m",), None)
    assert asked == []  # no burst after a failure
    cache.failed_at -= chart_live.FAIL_PAUSE
    cache.get("ETHUSDT", "30m", 500)
    assert cache.failed_at is None


def test_control_center_chart_is_built_once_reused_and_packed(monkeypatch) -> None:
    built = []

    def build(symbol, timeframe, series, **inputs):
        built.append(timeframe)
        return {"symbol": symbol, "timeframe": timeframe, "candles": [], "pad": "x" * GZIP_MIN_BYTES}

    monkeypatch.setattr(chart_live, "build_live_chart", build)
    monkeypatch.setattr(chart_live, "prefetch_candles", lambda *a, **k: None)
    server = DashboardServer(DashboardState(), port=0)
    server.start()
    try:
        url = f"http://127.0.0.1:{server.server.server_address[1]}/api/chart/live?symbol=BTCUSDT&tf=15m"
        with urllib.request.urlopen(url, timeout=10) as response:
            plain = response.read()
            assert response.headers.get("Content-Encoding") is None
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept-Encoding": "gzip"}), timeout=10) as response:
            packed = response.read()
            assert response.headers["Content-Encoding"] == "gzip" and response.headers["Vary"] == "Accept-Encoding"
        assert gzip.decompress(packed) == plain and json.loads(plain)["timeframe"] == "15m"
        assert built == ["15m", "30m", "4h"]  # both answers together: one chart plus the two behind the reading
    finally:
        server.stop()
