"""Live-Kurs der letzten Kerze jede Sekunde (chart_live.latest_candle, /api/chart/tick; Uzi 10.12.2026 "kurs live")."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.dashboard import chart_live


def rows(symbol, interval, limit, opened=datetime(2026, 12, 10, 12, 43, tzinfo=timezone.utc)):
    out = []
    for i in range(limit):
        start = opened - timedelta(minutes=limit - 1 - i)
        out.append(dict(symbol=symbol, timeframe=interval, open_time=start.isoformat(),
                        close_time=(start + timedelta(minutes=1)).isoformat(), open=100.0 + i, high=101.0 + i,
                        low=99.0 + i, close=100.5 + i, volume=3.0 + i, provenance="x", closed=i < limit - 1))
    return out


def test_latest_candle_gives_the_open_candle_of_the_chosen_market(monkeypatch):
    asked = []

    def spot(symbol, interval, limit):
        asked.append(("spot", symbol, interval, limit))
        return rows(symbol, interval, limit)

    def perp(symbol, interval, limit):
        asked.append(("perp", symbol, interval, limit))
        return rows(symbol, interval, limit)

    monkeypatch.setattr(chart_live, "TICK_CACHE", chart_live.TickCache(spot))
    monkeypatch.setattr(chart_live, "TICK_PERP_CACHE", chart_live.TickCache(perp))
    tick = chart_live.latest_candle("BTCUSDT", "1m", "perp")
    assert asked == [("perp", "BTCUSDT", "1m", 2)]
    assert tick["market"] == "perp" and tick["close"] == 101.5 and tick["closed"] is False
    assert tick["time"] == int(datetime(2026, 12, 10, 12, 43, tzinfo=timezone.utc).timestamp())
    assert chart_live.latest_candle("ETHUSDT", "5m", "spot")["market"] == "spot"
    assert chart_live.latest_candle("XMRUSDT", "1m", "spot")["market"] == "perp"  # XMR has perp candles only


def test_latest_candle_is_kept_one_second(monkeypatch):
    calls = []
    clock = [1000.0]
    monkeypatch.setattr(chart_live.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(chart_live, "TICK_CACHE", chart_live.TickCache(lambda s, i, n: calls.append(1) or rows(s, i, n)))
    chart_live.latest_candle("SOLUSDT", "1m", "spot")
    chart_live.latest_candle("SOLUSDT", "1m", "spot")
    assert len(calls) == 1
    clock[0] += 1.01
    chart_live.latest_candle("SOLUSDT", "1m", "spot")
    assert len(calls) == 2


def test_latest_candle_skips_index_charts_and_bad_input():
    assert chart_live.latest_candle("NDX", "1m", "spot") == {}
    assert chart_live.latest_candle("USDTD", "1h", "spot") == {}
    assert chart_live.latest_candle("DOGEUSDT", "1m", "spot") == {}
    assert chart_live.latest_candle("BTCUSDT", "7m", "spot") == {}


def test_latest_candle_reports_an_exchange_error(monkeypatch):
    def broken(*_):
        raise OSError("down")

    monkeypatch.setattr(chart_live, "TICK_CACHE", chart_live.TickCache(broken))
    tick = chart_live.latest_candle("BTCUSDT", "1m", "spot")
    assert "time" not in tick and "Börse" in tick["error"]


def test_public_server_serves_tick_and_book_fresh(monkeypatch):
    from src.dashboard import public_server

    assert public_server.QUERY_KEYS["/api/chart/tick"] == ("symbol", "tf", "market")
    assert "/api/chart/tick" not in public_server.PLAN_PATHS
    assert public_server.FAST_API_TTL == {"/api/chart/tick": 1.0, "/api/chart/depth": 1.0}
    assert public_server.max_age("/api/chart/tick?symbol=BTCUSDT") == "public, max-age=1"
    assert public_server.max_age("/api/chart/live?symbol=BTCUSDT") == "public, max-age=5"
    assert public_server.RATE_PER_MINUTE >= 300  # two charts: price and book every second plus the 5 s model
    monkeypatch.setattr(chart_live, "TICK_CACHE", chart_live.TickCache(rows))
    payload = json.loads(public_server.PublicDashboardServer.render_api(object(), "/api/chart/tick", {"symbol": "BTCUSDT", "tf": "1m", "market": "spot"}))
    assert payload["symbol"] == "BTCUSDT" and payload["close"] == 101.5


def test_chart_script_moves_the_last_candle_every_second():
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "const TICK_EVERY_MS = 1000;" in script
    assert "fetch(`/api/chart/tick?symbol=" in script
    assert "candles.update({ time: local(t.time)" in script
    assert "t.time >= last.time" in script  # an older answer never moves the chart back
    assert "if (!hovering) setLegend(null);" in script
