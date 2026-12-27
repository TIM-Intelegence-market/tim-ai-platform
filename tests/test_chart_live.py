"""Interactive TIM chart: data endpoint, drawings with origin time and labels, local scripts."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from src.dashboard import chart_live
from src.dashboard.app import DashboardServer, DashboardState
from src.dashboard.chart_live import (INTERVAL_SECONDS, KlineCache, build_live_chart, fetch_klines, market_structure,
                                      place_drawings, structure_drawings, structure_swings, trend_drawings)
from src.dashboard.pages.chart import APP_PATH, APP_SRC, APP_VERSION, CHART_SCRIPTS, LIB_PATH, render_chart_page

NOW = datetime(2026, 10, 26, 21, 10, tzinfo=timezone.utc)  # Monday evening
BASE = {"BTCUSDT": 113_000.0, "ETHUSDT": 4_050.0, "SOLUSDT": 196.0, "XMRUSDT": 340.0, "PAXGUSDT": 4_010.0}
LIB_SHA256 = "c7dda807d662a95b3d257119ed315cec669e3bdf5aaece75c480a39307f23540"


def _start(moment: datetime, interval: str) -> datetime:
    if interval == "1M":
        return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if interval == "1w":
        day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        return day - timedelta(days=day.weekday())
    seconds = INTERVAL_SECONDS[interval]
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, timezone.utc)


def _next(start: datetime, interval: str) -> datetime:
    if interval == "1M":
        return start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    return start + timedelta(seconds=INTERVAL_SECONDS[interval] if interval != "1w" else 7 * 86400)


def fake_fetch(calls: list | None = None):
    """Deterministic klines; the newest candle is still open, as on the exchange."""
    def fetch(symbol: str, interval: str, limit: int) -> list[dict]:
        if calls is not None:
            calls.append((symbol, interval, limit))
        assert symbol in BASE and interval in INTERVAL_SECONDS
        starts = [_start(NOW, interval)]
        while len(starts) < limit:
            previous = starts[0] - timedelta(seconds=INTERVAL_SECONDS[interval] if interval not in ("1w", "1M") else 1)
            starts.insert(0, _start(previous, interval))
        rows = []
        for start in starts:
            k = start.timestamp() / 3600
            mid = BASE[symbol] * (1 + 0.02 * math.sin(k / 9) + 0.01 * math.sin(k / 2.3))
            open_, close = mid * 0.999, mid * 1.001 if int(k) % 2 else mid * 0.998
            end = _next(start, interval)
            rows.append(dict(symbol=symbol, timeframe=interval, open_time=start.isoformat(), close_time=end.isoformat(),
                             open=open_, high=max(open_, close) * 1.002, low=min(open_, close) * 0.998, close=close,
                             volume=10 + int(k) % 7, provenance="TEST", closed=end <= NOW))
        return rows
    return fetch


def _model(symbol="ETHUSDT", tf="4h", runtime=None, calls=None) -> dict:
    return build_live_chart(symbol, tf, runtime, cache=KlineCache(fake_fetch(calls)), now=NOW)


def test_live_chart_draws_labelled_segments_from_their_origin() -> None:
    model = _model()
    assert model["symbol"] == "ETHUSDT" and model["timeframe"] == "4h" and len(model["candles"]) > 100
    assert model["candles"][-1]["closed"] is False and all(c["closed"] for c in model["candles"][:-1])
    labels = {d["label"] for d in model["drawings"]}
    for expected in ("1D VAH", "1D POC", "1D VAL", "1W POC", "1W VAH"):
        assert expected in labels, expected
    # A prior period's extreme names its period, so a prior month's low above today's price reads right.
    assert any(label.startswith("1M High · Vormonat ") for label in labels), labels
    assert any(label.startswith("1M Low · Vormonat ") for label in labels), labels
    times = [c["time"] for c in model["candles"]]
    market = chart_live.tab_label(model["symbol"])
    for d in model["drawings"]:
        assert d["label"].startswith(d["tf"]) and d["label"].strip()
        if d["group"] in ("structure", "trend"):
            assert d["mark"].startswith(f"{market} {d['tf']} "), d["mark"]
        if d["group"] == "structure":
            assert d["mark"].startswith(f"{market} {d['tf']} Struktur "), d["mark"]
        assert d["t1"] in times and d["t2"] in times and d["t1"] < d["t2"], d
        if d["group"] not in ("trend", "structure") and not d.get("curve"):  # a VWAP line runs with price
            assert d["t2"] == times[-1] and d["p1"] == d["p2"] == d["price"]
    if model["fib"]:
        assert model["fib"]["market"] == market and model["fib"]["tf"] == model["timeframe"]
    # Levels are segments, not lines across the chart: the previous day starts yesterday, not at the first candle.
    day = next(d for d in model["drawings"] if d["label"] == "1D VAH")
    assert day["t1"] == int(datetime(2026, 10, 25, tzinfo=timezone.utc).timestamp()) and not day["clipped"]
    high = next(d for d in model["drawings"] if d["label"].startswith("1D High"))
    assert high["t1"] >= day["t1"] and high["bars"] < len(times)


def test_open_candle_never_feeds_levels_or_structure() -> None:
    model = _model(tf="1h")
    open_time = model["candles"][-1]["time"]
    for d in model["drawings"]:
        if d["group"] in ("structure", "trend"):
            # Finished BOS/MSS and broken trend lines end on a closed candle; open structure levels and
            # unbroken trend lines run to the newest candle, but their price comes from closed candles only.
            assert d["t2"] < open_time or (d["group"] == "trend" and not d.get("broken")) or d.get("open")


def test_unknown_symbol_and_timeframe_fall_back_and_fetch_rejects_them() -> None:
    calls: list = []
    model = _model(symbol="DOGEUSDT", tf="7m", calls=calls)
    assert model["symbol"] == "BTCUSDT" and model["timeframe"] == "30m"
    assert {c[0] for c in calls} == {"BTCUSDT"}
    with pytest.raises(ValueError):
        fetch_klines("DOGEUSDT", "1h", 10)
    with pytest.raises(ValueError):
        fetch_klines("BTCUSDT", "7m", 10)


def test_btc_levels_come_from_the_runtime_series() -> None:
    runtime = {tf: [r for r in fake_fetch()("BTCUSDT", tf, 500) if r["closed"]] for tf in ("30m", "1h", "4h", "1d", "1w", "1M")}
    calls: list = []
    model = _model(symbol="BTCUSDT", runtime=runtime, calls=calls)
    assert model["level_source"].startswith("TIM-Runtime")
    assert calls == [("BTCUSDT", "4h", 1000)]  # only the shown candles are fetched
    eth = _model(symbol="ETHUSDT", runtime=runtime)
    assert eth["level_source"].startswith("Binance")


def test_intraday_groups_are_left_out_on_daily_charts() -> None:
    intraday = {d["group"] for d in _model(tf="1h")["drawings"]}
    daily = {d["group"] for d in _model(tf="1d")["drawings"]}
    assert "session" in intraday
    assert not daily & set(chart_live.INTRADAY_ONLY)


def test_cache_keeps_last_good_rows_when_the_exchange_fails() -> None:
    state = {"fail": False, "count": 0}

    def fetch(symbol, interval, limit):
        state["count"] += 1
        if state["fail"]:
            raise OSError("down")
        return [{"open_time": "2026-10-26T00:00:00+00:00", "close": 1.0}]

    cache = KlineCache(fetch)
    rows, error = cache.get("ETHUSDT", "1m", 5)
    assert rows and error is None
    assert cache.get("ETHUSDT", "1m", 5)[0] == rows and state["count"] == 1  # cached
    cache.rows[("ETHUSDT", "1m", 5)] = (cache.rows[("ETHUSDT", "1m", 5)][0] - 60, rows)
    state["fail"] = True
    again, error = cache.get("ETHUSDT", "1m", 5)
    assert again == rows and "nicht erreichbar" in error and "Stand von vor" in error
    # After a failure the exchange gets a pause: no further request, no second timeout for the page.
    count = state["count"]
    assert cache.get("SOLUSDT", "1h", 5) == ([], "Börse nicht erreichbar, neuer Versuch in Kürze.") and state["count"] == count
    assert KlineCache(fetch).get("ETHUSDT", "1m", 5) == ([], "Börse nicht erreichbar (OSError).")


def test_trend_line_ends_where_a_close_breaks_it() -> None:
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    highs = [10, 11, 12, 20, 12, 11, 10, 11, 12, 18, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 25, 26, 27]
    candles = [{"open_time": start + timedelta(hours=i), "open": h - 1, "high": h, "low": h - 2, "close": h - 0.5, "closed": True}
               for i, h in enumerate(highs)]
    lines = trend_drawings(candles, "1h", width=2, market="BTC")
    upper = next(d for d in lines if "Hochs" in d["label"])
    assert upper["label"] == "1h Trend Hochs ↓ gebrochen" and upper["mark"] == "BTC 1h Trend Hochs ↓ gebrochen"
    assert upper["start_price"] == 20 and upper["anchor_price"] == 18 and upper["broken"] and "gebrochen" in upper["label"]
    assert upper["end"] == candles[20]["open_time"].isoformat()  # first close above the falling line
    times = [int(c["open_time"].timestamp()) for c in candles]
    placed = place_drawings(lines, times)
    line = next(d for d in placed if "Hochs" in d["label"])
    assert line["finished"] and line["p1"] == pytest.approx(20) and line["p2"] == pytest.approx(20 - 17 / 3)


def test_page_for_eth_has_the_chart_but_no_btc_plans() -> None:
    page = render_chart_page(DashboardState(), "4h", None, "ETHUSDT")
    assert "data-symbol='ETHUSDT'" in page and "data-tf='4h'" in page
    assert "aria-current='page' title='Ethereum'>ETH</a>" in page
    assert "nur für BTC" in page and "eyebrow'>Analyse-Steckbrief" not in page and "class='tc-svg'" not in page
    assert "Lightweight Charts" in page and "Apache 2.0" in page


def test_vendored_library_is_the_checked_release() -> None:
    assert hashlib.sha256(CHART_SCRIPTS[LIB_PATH]).hexdigest() == LIB_SHA256
    assert CHART_SCRIPTS[LIB_PATH].startswith(b"/*!\n * @license\n * TradingView Lightweight Charts\xe2\x84\xa2 v4.2.3")
    assert (Path("src/dashboard/assets/vendor/LICENSE-lightweight-charts")).read_text().count("Apache License") >= 1
    app = CHART_SCRIPTS[APP_PATH].decode()
    assert "attributionLogo: false" in app and "http" not in app.replace("https://www.tradingview.com", "")
    assert "[data-keep-view]" in Path("src/dashboard/assets/auto_refresh.html").read_text()


def test_server_serves_scripts_and_live_json(monkeypatch) -> None:
    monkeypatch.setattr(chart_live, "CACHE", KlineCache(fake_fetch()))
    server = DashboardServer(DashboardState(), port=0)
    server.start()
    port = server.server.server_address[1]
    try:
        for path in (LIB_PATH, APP_PATH):
            with urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
                assert response.status == 200 and response.headers["Content-Type"].startswith("text/javascript")
                assert response.read() == CHART_SCRIPTS[path]
        with pytest.raises(HTTPError):
            urlopen(f"http://127.0.0.1:{port}/assets/chart/../vendor/LICENSE-lightweight-charts", timeout=5)
        with urlopen(f"http://127.0.0.1:{port}/api/chart/live?symbol=SOLUSDT&tf=15m", timeout=10) as response:
            model = json.loads(response.read())
        assert model["symbol"] == "SOLUSDT" and model["timeframe"] == "15m" and model["candles"] and model["drawings"]
        # The script tag carries the script's version, the API names it: an open tab reloads after an update.
        assert model["app_version"] == APP_VERSION
        with urlopen(f"http://127.0.0.1:{port}{APP_SRC}", timeout=5) as response:
            assert response.read() == CHART_SCRIPTS[APP_PATH]
        with urlopen(f"http://127.0.0.1:{port}/chart?symbol=SOLUSDT&tf=15m", timeout=5) as response:
            assert "script-src 'self' " in response.headers["Content-Security-Policy"]
            assert f"<script src='{APP_SRC}'>".encode() in response.read()
    finally:
        server.stop()


def test_tpo_profiles_count_periods_per_price_with_letters() -> None:
    from src.dashboard.chart_live import tpo_profiles

    day = datetime(2026, 10, 25, tzinfo=timezone.utc)
    rows = []
    for slot in range(48):  # a day that trades 100-110 all day and 110-120 only in period C (01:00)
        high, low = (120.0, 100.0) if slot == 2 else (110.0, 100.0)
        rows.append({"symbol": "ETHUSDT", "timeframe": "30m", "open_time": (day + timedelta(minutes=30 * slot)).isoformat(),
                     "close_time": (day + timedelta(minutes=30 * (slot + 1))).isoformat(), "open": low + 1, "high": high, "low": low, "close": high - 1, "volume": 1})
    profiles = tpo_profiles({"30m": rows}, datetime(2026, 10, 26, 3, tzinfo=timezone.utc))
    assert [p["day"] for p in profiles] == ["2026-10-25"]
    profile = profiles[0]
    assert profile["periods"] == 48 and not profile["running"] and profile["max_count"] == 48
    top = [r for r in profile["rows"] if r["price"] > 110]
    assert top and all(r["letters"] == "C" for r in top)
    assert all(r["single"] for r in top[:-1]) and not top[-1]["single"]  # single prints inside the profile; the extreme row is the tail
    body = [r for r in profile["rows"] if r["price"] < 110]
    assert all(r["count"] == 48 and r["letters"].startswith("ABC") and not r["single"] for r in body)
    assert profile["val"] <= profile["poc"] <= profile["vah"] <= 110.5  # VAH = top of the highest value row


def test_tpo_keeps_a_price_on_a_row_edge_in_its_own_row() -> None:
    from src.dashboard.chart_live import tpo_profiles

    day = datetime(2026, 10, 25, tzinfo=timezone.utc)
    rows = [{"symbol": "SOLUSDT", "timeframe": "30m", "open_time": (day + timedelta(minutes=30 * i)).isoformat(),
             "close_time": (day + timedelta(minutes=30 * (i + 1))).isoformat(), "open": 59.4, "high": 62.0 if i else 59.4, "low": 59.4,
             "close": 59.4, "volume": 1} for i in range(48)]
    profile = tpo_profiles({"30m": rows}, datetime(2026, 10, 26, 3, tzinfo=timezone.utc))[0]
    assert profile["step"] == 0.1 and profile["rows"][0]["price"] == 59.4 and profile["rows"][0]["count"] == 48


def test_live_chart_carries_tpo_only_on_intraday_views() -> None:
    intraday = _model(tf="30m")
    assert intraday["tpo"] and intraday["tpo"][-1]["running"] and "tpo" in intraday["default_groups"]
    assert all(set(p) >= {"day", "label", "start", "end", "rows", "poc", "vah", "val", "step", "max_count"} for p in intraday["tpo"])
    assert _model(tf="1d")["tpo"] == []
    app = CHART_SCRIPTS[APP_PATH].decode()
    assert "attachPrimitive(tpo)" in app and "useMediaCoordinateSpace" in app


# --- BOS / MSS (swing structure) -----------------------------------------------------------------

def _path(points: list[float], start: datetime = datetime(2026, 10, 1, tzinfo=timezone.utc)) -> list[dict]:
    """Candles walking through ``points`` (close of each candle); the wick in the direction of the
    candle is 10 long, the other one 5, so neighbouring candles never share a high or low."""
    rows, previous = [], points[0]
    for i, close in enumerate(points):
        t = start + timedelta(hours=i)
        up = close >= previous
        rows.append({"open_time": t, "open": previous, "close": close, "high": max(previous, close) + (10 if up else 5),
                     "low": min(previous, close) - (5 if up else 10), "closed": True})
        previous = close
    return rows


def _kinds(events: list[dict]) -> list[tuple]:
    return [(e["kind"], e["direction"]) for e in events]


def test_structure_swings_count_equal_highs_and_lows() -> None:
    # Double top: two candles with the same high. The plain pivot rule (strictly higher than all
    # neighbours) finds neither; the structure swing takes the second one.
    candles = _path([100, 110, 120, 130, 130, 120, 110, 100, 90])
    for c in candles:
        c["high"] = max(c["open"], c["close"])
        c["low"] = min(c["open"], c["close"])
    candles[3]["high"] = candles[4]["high"] = 135
    highs = [s for s in structure_swings(candles, 2) if s["kind"] == "HIGH"]
    assert [(s["index"], s["price"]) for s in highs] == [(4, 135)]


def test_bos_needs_a_close_and_a_wick_is_only_a_sweep() -> None:
    up = [100, 120, 140, 160, 150, 140, 130, 140, 150, 160, 185]
    events = market_structure(_path(up), "1h", 2)["events"]
    assert [(e["kind"], e["direction"], e["level"], e["break_index"]) for e in events] == [("BOS", "UP", 170, 10)]
    # Same path but the last close stays below the swing high (only the wick goes through): no break.
    candles = _path(up)
    candles[-1]["close"], candles[-1]["high"] = 165, 190
    assert market_structure(candles, "1h", 2)["events"] == []


def test_pullback_inside_an_uptrend_is_not_an_mss() -> None:
    # Higher highs with a small internal dip: the internal swing low breaks, the protected low holds.
    path = [100, 120, 140, 165, 150, 140, 130, 140, 160, 180, 200, 190, 185, 175, 185, 190, 180, 170, 160, 170, 180, 200, 220, 230]
    result = market_structure(_path(path), "1h", 2)
    assert all(kind == "BOS" for kind, _ in _kinds(result["events"])), _kinds(result["events"])
    assert result["trend"] == "UP"
    # The old rule (any close against the last break = MSS) flips here twice: MSS down on the dip, MSS up after it.
    from src.dashboard.chart_model import structure_events
    assert [e["kind"] for e in structure_events(_path(path), "1h", 2)] == ["BOS", "MSS", "MSS"]


def test_close_below_the_strong_low_is_an_mss_and_starts_a_downtrend() -> None:
    path = [100, 120, 140, 160, 150, 140, 130, 140, 160, 180, 200, 190, 180, 170, 150, 125, 110, 100, 95, 90, 100, 105, 100, 95, 85, 80, 70]
    result = market_structure(_path(path), "1h", 2)
    kinds = _kinds(result["events"])
    assert ("MSS", "DOWN") in kinds
    mss = next(e for e in result["events"] if e["kind"] == "MSS")
    assert mss["level"] == 120  # the higher low (130 - 10) that launched the move to the high
    assert mss["swing_time"] < mss["break_time"]
    assert result["trend"] == "DOWN"
    after = kinds[kinds.index(("MSS", "DOWN")) + 1:]
    assert after and all(k == ("BOS", "DOWN") for k in after)


def test_structure_is_causal_future_candles_do_not_change_past_events() -> None:
    path = [100, 120, 140, 160, 150, 140, 130, 140, 160, 180, 200, 190, 180, 170, 150, 125, 110, 100, 95, 90, 100, 105]
    candles = _path(path + [100, 95, 85, 80, 70, 90, 120, 150])
    full = market_structure(candles, "1h", 2)["events"]
    for n in range(10, len(candles)):
        partial = market_structure(candles[:n], "1h", 2)["events"]
        assert partial == [e for e in full if e["break_index"] < n]


def test_structure_drawings_show_open_levels_and_labels() -> None:
    path = [100, 120, 140, 160, 150, 140, 130, 140, 160, 180, 200, 190, 180, 185, 195, 205, 215]
    candles = _path(path)
    candles.append({**candles[-1], "open_time": candles[-1]["open_time"] + timedelta(hours=1), "close": 400, "high": 410, "closed": False})
    drawings = structure_drawings(candles, "1h", market="BTC")
    names = [d["name"] for d in drawings]
    assert "Strong Low" in names
    assert all(d["label"].startswith("1h ") for d in drawings)
    assert all(d["mark"].startswith("BTC 1h Struktur ") for d in drawings)
    from src.dashboard.public_en import english_text
    assert all("Structure" in english_text(d["mark"]) for d in drawings)
    for d in drawings:
        assert d["price"] < 400  # the open candle never sets a level
    finished = [d for d in drawings if not d.get("open")]
    assert finished and all(d["end"] > d["start"] for d in finished)
    times = [int(c["open_time"].timestamp()) for c in candles]
    for d in place_drawings(drawings, times):
        assert d["finished"] is (not d.get("open"))
        if not d.get("open"):
            assert d["t1"] < d["tm"] < d["t2"] or d["t2"] - d["t1"] <= 3600


def test_market_only_adds_mark_and_keeps_old_labels_and_names() -> None:
    path = [120, 110, 100, 110, 120, 130, 140, 130, 120, 110, 100, 110, 120, 130, 140, 150, 160, 150, 140, 130, 120, 110, 100]
    candles = _path(path)
    for build, pattern in (
        (structure_drawings, r"^1h (BOS|MSS) [↑↓]$|^1h Strong (Low|High)$|^1h BOS-Ziel [↑↓]$"),
        (trend_drawings, r"^1h Trend (Hochs|Tiefs) [↑↓→]( gebrochen)?$"),
    ):
        plain = build(candles, "1h")
        with_market = build(candles, "1h", market="BTC")
        assert plain and len(plain) == len(with_market)
        assert [d["label"] for d in with_market] == [d["label"] for d in plain]
        assert [d["name"] for d in with_market] == [d["name"] for d in plain]
        assert all("mark" not in d for d in plain)
        assert all(re.fullmatch(pattern, d["label"]) for d in plain), [d["label"] for d in plain]
        method = "Struktur" if build is structure_drawings else "Trend"
        assert all(d["mark"].startswith(f"BTC 1h {method} ") for d in with_market)
    from src.dashboard.public_en import english_chart_model
    drawings = structure_drawings(candles, "1h", market="BTC")
    english = english_chart_model({"drawings": drawings})["drawings"]
    assert all(d["mark"].startswith("BTC 1h Structure ") for d in english)
    trend = trend_drawings(candles, "1h", market="BTC")
    translated = {d["mark"] for d in english_chart_model({"drawings": trend})["drawings"]}
    assert all(m.startswith("BTC 1h Trend ") for m in translated)
    assert "mark" not in english_chart_model({"drawings": [{"label": "1h BOS ↑"}]})["drawings"][0]


def test_running_plan_carries_its_stop_steps():
    from src.dashboard import plan_journal as pj

    times = [1_761_271_200 + 1800 * i for i in range(20)]  # 2025-10-24 02:00 UTC, 30m apart
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    entry = {"id": "run1", "status": "FILLED", "direction": "LONG", "entry": 100.0, "fill_price": 100.0, "stop": 99.0,
             "targets": [101.5, 102.0, 103.0], "created_at": iso(times[2]), "filled_at": iso(times[3]), "tp_hits": [],
             "stop_rule": pj.STOP_RULE_COST, "stop_path": [[iso(times[6]), 100.4, pj.KIND_COSTS], [iso(times[9] + 60), 100.9, pj.KIND_SWING]]}
    closed = {**entry, "id": "done1", "status": "CLOSED", "closed_at": iso(times[12]), "exit_reason": "TRAIL_STOP", "net_r": 0.5}
    plans = {p["id"]: p for p in chart_live.plan_overlays({"mid": [entry, closed]}, times)}
    run = plans["run1"]
    assert [s[0] for s in run["stop_steps"]] == [times[3], times[6], times[9]] and run["stop_now"] == 100.9
    assert plans["done1"]["stop_steps"] == []


def test_trades_are_drawn_as_position_boxes_and_the_moved_stop_stays_a_step_line():
    """TIM's trades as long/short boxes (Uzi 30.10.2026): zones, labels and the reward/risk ratio are
    drawn on the canvas; the stop TIM moved keeps its own orange step line."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "candles.attachPrimitive(positions);" in script
    for text in ("Offener G&V", "Chance/Risiko", "Wartet auf Einstieg", "Open P&L", "Reward/Risk"):
        assert text in script
    assert "lineType: LWC.LineType.WithSteps" in script and "title: T.slNow" in script
    assert "positions.groups = groups;" in script  # the box follows the plan layer's checkbox
    # Paper trades say paper, market and timeframe on every label/marker (B2), without doubling a timeframe already in the name.
    assert "function paperPlanName(plan)" in script and "`${EN ? 'Paper' : 'Papier'} · BTC · ${plan.label}${tf}`" in script
    assert script.count("paperPlanName(plan)") >= 3
    assert "const name = `${paperPlanName(plan)} · ${g.long ? 'Long' : 'Short'}`;" in script
    assert "`${paperPlanName(plan)} ${long ? 'Long' : 'Short'}`" in script
    assert "String(plan.label || '').toLowerCase().includes(String(plan.timeframe).toLowerCase())" in script
    # N5: only the axis title of the entry line stays short; box labels and arrows keep the full name.
    assert "const entryLeg = [plan.entry, '#70a7ff', 2, waiting ? 'dashed' : 'solid', `${plan.label} ${side}`];" in script
    assert "const entryLeg = [plan.entry, '#70a7ff', 2, waiting ? 'dashed' : 'solid', `${name} ${side}`];" not in script


def test_tape_order_book_and_gex_labels_name_method_market_and_time():
    """B2/N1/N2: Tape names its timeframe, order book keeps its old short marks, GEX names market and time."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    # N1: spanCandles only sizes the price rows, it is not the window of the zones.
    assert "Tape ${model.timeframe || '?'} · ${z.hits}× ${who} · ${shortQty(z.qty)} ${unit}" in script
    assert "TAPE_T.window" not in script and "spanCandles` candles" not in script and "spanCandles` Kerzen" not in script
    # N2: buy/sell in the order book is a resting order, not a direction; the old short marks return exactly.
    assert "book: 'Order book', at: 'as of'" not in script and "book: 'Orderbuch', at: 'Stand'" not in script
    assert "bookClock" not in script and "bookStamp" not in script
    assert "${DEPTH_T.book}" not in script and "DEPTH_T.at" not in script
    assert "const text = w ? `${b.ask ? DEPTH_T.sell : DEPTH_T.buy} ${where} · ${shortQty(b.qty)} ${unit} · ${standText(w)}` : `${where} · ${shortQty(b.qty)}`;" in script
    assert "Deribit, ${gexUnit} index" in script and "stamp.slice(0, 10)} ${stamp.slice(11, 16)} UTC" in script
    assert "const name = narrow() ? d.label : d.mark || d.label;" in script  # Runde 4: breit weiter d.mark, schmal d.label


def test_lines_on_the_same_spot_share_one_name_and_one_axis_box():
    """Uzi 11.11.2026: "1h Trend lows" and "1h BOS target" started at the same swing low and their names
    lay on top of each other; "1D Low" and "1h BOS target" had two axis boxes with the same price; two
    bubble numbers covered each other. Names merge, the axis box merges only at the same price."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    block = script[script.index("function labelLines(groups) {"):script.index("function setLegend(bar)")]
    assert "twin.marker.text = twin.names.slice(0, 2).join(' · ')" in block
    # Uzi 21.11.2026: names only on the chart, no level boxes on the price axis (neither name nor number).
    assert "item.series.applyOptions({ lastValueVisible: false, title: '' })" in block
    assert script.count("labelLines(groups);") == 2  # after drawing and after a layer tick changes
    bubbles = script[script.index("const bubbles = {"):script.index("candles.attachPrimitive(bubbles);")]
    assert "if (!texts.some(b =>" in bubbles


def test_open_tab_reloads_once_when_the_server_runs_a_newer_script():
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "if (reloadOnNewVersion(next.app_version)) return;" in script
    assert "sessionStorage.getItem('tim-chart-reloaded') === version" in script  # one reload per version, no loop


def test_layers_are_sorted_in_named_layouts():
    """Uzi 09.11.2026: indicators only in named layouts. TIM's layouts name layers the server knows;
    own layouts stay in the browser; the single ticks sit folded under the layout menu."""
    from src.dashboard.pages.chart import _live_section

    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    block = script[script.index("const CATEGORIES = ["):script.index("const BASE = [")]
    names = re.findall(r"'([a-z_]+)'", "".join(re.findall(r"groups: \[([^\]]*)\]", block)))
    # Every layer of the chart sits in exactly one category of the edit panel.
    assert sorted(names) == sorted(chart_live.GROUP_NAMES) and len(names) == len(set(names))
    # Working layouts: one click each, and the levels and the structure join every one of them.
    assert "const BASE = ['day', 'week', 'month', 'naked', 'structure', 'trend'];" in script
    assert "layout.groups ? (layout.clean ? layout.groups : BASE.concat(layout.groups)) : model.default_groups" in script
    layouts = script[script.index("const TIM_LAYOUTS = ["):script.index("function ownLayouts()")]
    assert re.findall(r"id: '(tim:[a-z]+)'", layouts) == ["tim:read", "tim:orderflow", "tim:footprint", "tim:tpo", "tim:vp", "tim:positioning",
                                                          "tim:macro", "tim:trades", "tim:pro", "tim:exo", "tim:exovp", "tim:exotpo", "tim:usdtd", "tim:gammazones", "tim:desk", "tim:ai", "tim:tape", "tim:mine", "tim:nasdaq", "tim:order", "tim:gex", "tim:standard"]
    used = set(re.findall(r"'([a-z_]+)'", "".join(re.findall(r"groups: \[([^\]]*)\]", layouts))))
    assert used <= set(chart_live.GROUP_NAMES)
    # The footprint layout follows Uzi's reference (MMT "Footprint Delta"): delta bars per price row, delta per candle, open interest.
    assert "id: 'tim:footprint', name: L.footprint, market: 'perp', fp: 'delta', groups: ['fp', 'bubbles', 'delta', 'oi']" in layouts
    assert "id: 'tim:pro', name: L.pro, symbol: 'BTCUSDT', tf: '15m', market: 'perp', fp: 'profile', groups:" in layouts
    assert "if (fpStyle !== 'cells') { drawDeltaBars(ctx, mediaSize, scale, step, barWidth, perStep); return; }" in script
    assert "delta" in chart_live.GROUP_NAMES and "delta" not in chart_live.DEFAULT_GROUPS
    # Exo layouts (PDF Resources_PDF, 15.11.2026): the trader's settings are kept as shown, and the new layers start hidden.
    assert "bubbles: { small: 2, medium: 3, large: 4.5 }" in script
    assert "vp: { lookback: 240, valueArea: 0.7, placement: 'right', rows: 130, width: 40, offset: 13" in script
    assert "vpoc: { threshold: 0.5" in script
    assert {"bubbles_exo", "vp_range", "vpoc"} <= set(chart_live.GROUP_NAMES)
    assert not {"bubbles_exo", "vp_range", "vpoc"} & set(chart_live.DEFAULT_GROUPS)
    assert "tim-chart-layouts-v1" in script and "saveGroups(now); applyVisibility(now); layoutChanged();" in script
    html = _live_section("BTCUSDT", "30m")
    assert "id='tc-live-layouts'" in html
    assert html.index("<details class='tc-live__edit'>") < html.index("id='tc-live-layers'") < html.index("</details>")


def test_chart_script_names_no_third_party_trader():
    """Uzi 09.11.2026: the name must not show anywhere on /chart."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "mentor" not in script.lower() and "bronxc" not in script.lower()


def test_two_charts_side_by_side_are_independent() -> None:
    """Uzi 09.11.2026: a second chart next to the first, each with its own coin, timeframe and layout."""
    from src.dashboard.pages.chart import _live_section
    from src.dashboard.public_en import chart_page

    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    # One start per pane; ids and browser memory carry the pane suffix, so the panes never overwrite each other.
    assert "function start(PANE)" in script and "start('');" in script and "start('-2')" in script
    for key in ("tim-chart-layers-v1", "tim-chart-market-v1", "tim-chart-fp-style-v1",
                "tim-chart-layers-known-v1", "tim-chart-layout-active-v1"):
        assert f"'{key}' + PANE" in script, key
    for element in ("tc-live-chart", "tc-live-legend", "tc-live-status", "tc-live-layers", "tc-live-layouts"):
        assert f"getElementById('{element}' + PANE)" in script, element
    assert "'tim-chart-layouts-v1';" in script  # own layouts are shared by both panes
    # The second pane never touches the address: only the first one writes ?tf= and navigates.
    assert script.count("history.replaceState") == 1 and script.count("location.href = ") == 1
    for page in (_live_section("BTCUSDT", "15m"), chart_page("BTCUSDT", "15m")):
        assert page.count("data-action='split'") == 2
        assert "id='tc-split'" in page and "id='tc-pane'" in page
        assert "id='tc-pane-2' hidden data-symbol='BTCUSDT' data-tf='1h'" in page
        for element in ("tc-live-chart", "tc-live-legend", "tc-live-status", "tc-live-layers", "tc-live-layouts"):
            assert page.count(f"id='{element}'") == 1 and page.count(f"id='{element}-2'") == 1
        assert page.count("<script src=") == 2  # the library and the chart script load once for both panes
    assert "data-tf='15m'>" in _live_section("BTCUSDT", "1h").split("id='tc-pane-2'")[1].split(">", 1)[0] + ">"


def test_footprint_has_a_profile_style() -> None:
    """Uzi 10.11.2026: "Footprint profile" = volume per price next to a slim candle, as a third footprint view."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "const FP_STYLES = ['cells', 'delta', 'profile'];" in script
    assert "fpProfile: 'Footprint: Profil'" in script and "fpProfile: 'Footprint: profile'" in script
    assert "room * total / maxVolume" in script  # bar length is the volume at the price, not the delta


def test_indicator_bands_live_in_their_own_window_below_the_chart() -> None:
    """Uzi 10.11.2026: CVD, open interest and the like get a window of their own under the chart, not lines across the candles."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "const sub = LWC.createChart(subBox," in script
    for scale in ("cvd_spot", "cvd_perp", "delta", "oi_z", "funding", "premium", "dom_btc", "dom_usdt"):
        assert re.search(r"= sub\.add\w+Series\(\{[^;]*priceScaleId: '" + scale + "'", script), scale
        assert not re.search(r"= chart\.add\w+Series\(\{[^;]*priceScaleId: '" + scale + "'", script), scale
    # The candles keep their height: the price scale of the upper chart no longer shrinks per band.
    assert "bottom: 0.18 + BAND" not in script
    assert "subscribeVisibleLogicalRangeChange" in script and "function alignSub()" in script


def test_the_chart_head_names_the_age_of_the_last_candle_and_warns_when_stale() -> None:
    """Hermes 17.11.2026: a 30m candle looks the same with a stopped supply as in a calm market."""
    model = _model("BTCUSDT", "30m")
    assert model["last_closed"] and model["stale_after_seconds"] == INTERVAL_SECONDS["30m"] + 300
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "letzte Kerze ${at}, vor ${min} min" in script and "tc-live-status--stale" in script


def test_a_first_visit_starts_in_the_lesen_layout_with_few_layers() -> None:
    """Hermes 17.11.2026: 21 of 35 layers were on at the first visit; Lesen shows the base levels, sessions, VWAP, plans."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "{ id: 'tim:read', name: L.read, groups: READ }" in script
    assert "=== null ? (START_LAYOUT && !PANE ? START_LAYOUT : 'tim:read') : ''" in script
    base = re.search(r"const BASE = \[([^\]]*)\]", script).group(1).count("'") // 2
    read = re.search(r"const READ = \[([^\]]*)\]", script).group(1).count("'") // 2
    assert base + read <= 9


def test_the_nasdaq_index_gets_no_stale_warning_and_reset_keeps_tim_standard() -> None:
    """Prüfung 17.11.2026: the delayed index has no candles after the US close; "Zurücksetzen" must stay on TIM Standard."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    reset = script[script.index("action.dataset.action === 'reset'"):]
    assert "saveGroups(groups);" in reset[:400] and "removeItem(STORE)" not in reset[:400]
    assert "return START_LAYOUT && !PANE ? START_LAYOUT : 'tim:read'; }  // no storage" in script


def test_the_reading_page_keeps_its_own_browser_memory() -> None:
    """Uzi 23.11.2026: /reading is the live chart on the AI overlay; its choices must not change /chart."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    for key in ("tim-chart-layers-v1", "tim-chart-market-v1", "tim-chart-layers-known-v1", "tim-chart-layout-active-v1", "tim-chart-fp-style-v1"):
        assert f"'{key}' + PANE + SPACE" in script, key
    assert "viewRange(activeLayout() === 'tim:ai' ? 34 : (start && start.view) || 168)" in script


def test_lagebild_and_gehirn_trades_become_chart_plans(tmp_path) -> None:
    """Uzi 15.12.2026: Lagebild and KI-Gehirn on the chart, the old rule journals start hidden."""
    import json

    lage = {"trades": [
        {"id": "l1", "richtung": "LONG", "einstieg": 100.0, "stop": 99.0, "eroeffnet": "2026-12-15T10:00:00+00:00",
         "laeufer": {"status": "OFFEN", "ziel_1_preis": 101.5, "ziel_rest": 104.0, "ziel_1": "2026-12-15T10:30:00+00:00", "stop_aktiv": 100.14}},
        {"id": "l2", "richtung": "SHORT", "einstieg": 100.0, "stop": 101.0, "eroeffnet": "2026-12-15T08:00:00+00:00",
         "laeufer": {"status": "GESCHLOSSEN", "ziel_1_preis": 98.5, "ziel_rest": None, "geschlossen": "2026-12-15T09:00:00+00:00",
                     "netto_r": -1.1, "grund": "STOP"}},
        {"id": "l3", "richtung": "LONG", "einstieg": 100.0, "stop": 99.0, "eroeffnet": "2026-12-15T11:00:00+00:00",
         "laeufer": {"status": "UEBERSPRUNGEN"}}]}
    gehirn = {"schema": "tim_gehirn_papier/1", "trades": [{"id": "g1", "zeit_s": 1797328800, "beine": [
        {"gruppe": "KI", "richtung": "SHORT", "einstieg": 100.0, "stop": 101.0, "ziel": 97.0, "status": "ZU", "ende_s": 1797332400,
         "netto_r": 2.8, "grund": "ZIEL"},
        {"gruppe": "ZUFALL", "richtung": "LONG", "einstieg": 100.0, "stop": 99.0, "ziel": 103.0, "status": "OFFEN"}]}]}
    (tmp_path / "lage.json").write_text(json.dumps(lage))
    (tmp_path / "gehirn.json").write_text(json.dumps(gehirn))
    journals = chart_live.load_plan_journals({"lagebild": tmp_path / "lage.json", "gehirn": tmp_path / "gehirn.json",
                                              "short": tmp_path / "missing.json"})
    assert [e["id"] for e in journals["lagebild"]] == ["l1", "l2"]  # skipped trades are not drawn
    running = journals["lagebild"][0]
    assert running["status"] == "FILLED" and running["targets"] == [101.5, 104.0] and running["stop_path"][0][1] == 100.14
    assert journals["lagebild"][1]["status"] == "CLOSED" and journals["lagebild"][1]["net_r"] == -1.1
    assert len(journals["gehirn"]) == 1 and journals["gehirn"][0]["direction"] == "SHORT"  # only the model's leg, not the random twin
    assert journals["gehirn"][0]["closed_at"].startswith("2026-12-15T11:00")
    assert {"plans_lagebild", "plans_gehirn"} <= set(chart_live.DEFAULT_GROUPS)
    assert not {"plans_short", "plans_mid", "plans_long"} & set(chart_live.DEFAULT_GROUPS)
    assert chart_live.PLAN_JOURNALS["short"] == ("plans_short", "Regel 15m")  # names the rule, not a direction
    times = [1797314400 + 1800 * i for i in range(20)]
    plans = chart_live.plan_overlays(journals, times)
    assert {p["group"] for p in plans} == {"plans_lagebild", "plans_gehirn"}
    assert next(p for p in plans if p["id"] == "l1")["stop_now"] == 100.14
    assert next(p for p in plans if p["id"] == "l1")["timeframe"] == "1D/4h"
    assert next(p for p in plans if p["id"] == "g1")["timeframe"] == "4h/15m/1m"


def test_plan_limit_is_per_layer_and_gehirn_says_perp() -> None:
    """Codex 15.12.2026: hidden old rule plans must not push Lagebild trades out; the KI-Gehirn trades perp prices."""
    times = [1797314400 + 60 * i for i in range(200)]
    def entry(i):
        at = datetime.fromtimestamp(times[i], tz=timezone.utc).isoformat()
        return {"id": f"x{i}", "direction": "LONG", "status": "CLOSED", "entry": 100.0, "stop": 99.0, "targets": [101.0],
                "created_at": at, "filled_at": at, "closed_at": at, "net_r": 0.0}
    journals = {"short": [entry(i) for i in range(10, 60)], "lagebild": [entry(1)], "gehirn": [entry(2)]}
    plans = chart_live.plan_overlays(journals, times)
    assert sum(p["group"] == "plans_short" for p in plans) == chart_live.PLAN_LIMIT
    assert {"plans_lagebild", "plans_gehirn"} <= {p["group"] for p in plans}
    assert next(p for p in plans if p["journal"] == "gehirn")["market"] == "perp"
    assert next(p for p in plans if p["journal"] == "lagebild")["market"] == "spot"


def test_english_plan_labels_keep_the_market() -> None:
    from src.dashboard.public_en import english_chart_model

    model = {"plans": [{"label": "KI-Gehirn (Perp)"}, {"label": "Lagebild (Spot)"}, {"label": "Regel 15m"}, {"label": "Struktur 30m (Spot)"}]}
    assert [p["label"] for p in english_chart_model(model)["plans"]] == ["AI brain (perp)", "Market picture (spot)", "Rule 15m", "Structure 30m (spot)"]


def _node(js: str) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt: der Skript-Ausschnitt wird nicht ausgefuehrt")
    return subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=60).stdout


def _chart_script() -> str:
    return (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")


def test_narrow_names_that_cover_each_other_or_reach_past_the_edge_get_no_room():
    """Runde 4: die reine Zeichenregel (Rechtecke rein, sichtbare Texte raus) mit node: der Name nahe am Preis
    zuerst; ein Text, der einen schon gesetzten ueberdeckt oder links oder rechts aus der Zeichenflaeche ragt,
    bleibt weg, zwei getrennte bleiben beide."""
    script = _chart_script()
    start = script.index("function visibleTexts(rects, left, right, gap = 4) {")
    rule = script[start:script.index("\n  }\n", start) + 4]
    out = _node(rule + """
const a = { id: 'a', x: 100, y: 100, w: 80, h: 12 }, b = { id: 'b', x: 150, y: 100, w: 60, h: 12 };
const c = { id: 'c', x: 300, y: 100, w: 60, h: 12 }, d = { id: 'd', x: 100, y: 140, w: 80, h: 12 }, e = { id: 'e', x: -10, y: 100, w: 30, h: 12 };
const names = rects => visibleTexts(rects, 0, 390).map(r => r.id);
console.log(JSON.stringify([names([a, b]), names([b, a]), names([a, c]), names([a, d]), names([a, e]), names([{ id: 'f', x: 340, y: 100, w: 60, h: 12 }])]));
""")
    # a und b liegen uebereinander: der zuerst genannte (naeher am Preis) bleibt; c und d sind getrennt; e und f ragen ueber den Rand.
    assert json.loads(out) == [["a"], ["b"], ["a", "c"], ["a", "d"], ["a"], []]


def test_narrow_chart_shows_the_short_label_and_the_wide_chart_the_long_name():
    """Runde 4: narrow() misst den eigenen Chart-Behaelter (nicht den Bildschirm) bei jedem Zeichnen neu und
    steuert in labelLines d.label gegen d.mark; nach dem Zusammenfassen gleicher Hoehen fallen ueberdeckte Namen weg."""
    script = _chart_script()
    assert "const NARROW_PX = 600;" in script and "const narrow = () => box.clientWidth < NARROW_PX;" in script
    block = script[script.index("function labelLines(groups) {"):script.index("function setLegend(bar)")]
    assert "const name = narrow() ? d.label : d.mark || d.label;" in block
    assert "const text = named.has(item) ? name + (d.clipped ? ' ←' : '') : '';" in block
    assert "if (narrow()) hideCoveredNames(markers);" in block          # erst hinter twin, wie bestellt
    assert block.index("twin.series.setMarkers([twin.marker]);") < block.index("if (narrow()) hideCoveredNames(markers);")
    # Das Rechteck: x aus timeToCoordinate, Breite mit measureText in der Schrift des Charts, y aus dem Preis der Linie,
    # eine Textzeile hoch; ist x oder y nicht bestimmbar, bleibt der Text.
    assert "const x = scale.timeToCoordinate(m.marker.time), y = m.series.priceToCoordinate(m.price);" in block
    assert "if (x === null || y === null) continue;" in block
    assert "nameCtx.measureText(m.marker.text).width" in block and "rects.push({ x: x - w / 2, y: mitte - 6, w, h: 12, m });" in block
    assert "nameCtx.font = NAME_FONT;" in block          # measureText in der Schrift des Charts (12 px, Familie der Bibliothek)
    assert "const NAME_FONT = '12px -apple-system, BlinkMacSystemFont, \\'Trebuchet MS\\', Roboto, Ubuntu, sans-serif';" in script
    assert "Math.abs(a.price - model.last) - Math.abs(b.price - model.last)" in block   # naeher am aktuellen Preis zuerst
    assert "const stay = new Set(visibleTexts(rects, 0, right));" in block
    assert "const scale = chart.timeScale(), right = scale.width(), barSpacing = scale.options().barSpacing;" in block
    # Korrektur zu Runde 4: Form und Abstand kommen aus dem aktuellen Kerzenabstand (nameOffset), nicht aus festen Werten.
    assert "const mitte = y + nameOffset(barSpacing, m.marker.size, m.marker.position === 'aboveBar');" in block
    assert "NAME_SHAPE" not in script
    assert "r.m.marker.text = ''; r.m.series.setMarkers([r.m.marker]);" in block


def test_narrow_market_picture_is_two_short_lines_and_never_reads_like_tims_stand():
    """Runde 4: die Lagebild-Marke am Handy hat genau zwei Zeilen und kein "Stand" am Anfang."""
    script = _chart_script()
    start = script.index("const lines = narrow() ? [")
    lines = script[start:script.index("PT.own];", start) + len("PT.own];")]
    assert lines.count("`${PT.notStand} · ${when}`") == 1
    assert "`${PT.now} ${picture.market || 'BTC'}: ${PT.sides[picture.side]}, ${PT.untested}`" in lines
    # Der weite Text bleibt daneben, hinter if (!narrow()).
    tail = script[start:script.index("label(ctx, lines.join('\\n')", start)]
    assert "if (!narrow()) {" in tail and "const stamp = `${PT.standAt} ${when} Berlin`;" in tail
    assert "const when = picture.when || (EN ? 'time unknown' : 'Zeit unbekannt');" in script   # Zeit unbekannt: der vorhandene Text
    for word in ("now: 'Market picture'", "untested: 'untested'", "notStand: \"not TIM's stand\"", "now: 'Lagebild'", "untested: 'ungetestet'", "notStand: 'nicht TIMs Stand'"):
        assert word in script
    pt = script[script.index("const PT = EN"):script.index("  // Paper trade labels")]
    out = _node("let EN;\nconst lage = (en, when) => {\n  EN = en;\n" + pt + "\nconst narrow = () => true, picture = { market: 'BTC', side: 'LONG' };\n" + lines
                + "\nreturn lines; };\nconsole.log(JSON.stringify([lage(false, '27.12. 15:07'), lage(true, '27.12. 15:07'), lage(false, 'Zeit unbekannt')]));\n")
    assert json.loads(out) == [["Lagebild BTC: Long, ungetestet", "nicht TIMs Stand · 27.12. 15:07"],
                               ["Market picture BTC: Long, untested", "not TIM's stand · 27.12. 15:07"],
                               ["Lagebild BTC: Long, ungetestet", "nicht TIMs Stand · Zeit unbekannt"]]


def test_wide_charts_keep_every_long_text():
    """Runde 4: breit bleibt alles wie bisher; nur narrow() kuerzt Fib, Tape, GEX-Fusszeile, Papier-Trades und die Namen."""
    script = _chart_script()
    for text in (
        "` · ${narrow() ? '' : leg.market ? `${leg.market} ` : ''}Fib ${leg.tf}`",                         # Fib: schmal ohne Markt
        ": `Tape ${model.timeframe || '?'} · ${z.hits}× ${who} · ${shortQty(z.qty)} ${unit}${verdictText}`;",  # Tape: breit mit Vorsatz
        "? `${z.hits}× ${who} · ${shortQty(z.qty)} ${unit}${verdictText}`",                                 # Tape: schmal wie 7e047b21
        ": `Deribit, ${gexUnit} index ${gexSpot}${stamp ? ` · ${stamp.slice(0, 10)} ${stamp.slice(11, 16)} UTC` : ''} · ${gexTail}`, 10, 46);",
        "? `Deribit, index ${gexSpot}${stamp ? ` · ${stamp.slice(11, 16)} UTC` : ''} · ${gexTail}`",        # GEX-Fusszeile: schmal wie 7e047b21
        "if (narrow()) return `${EN ? 'Paper' : 'Papier'} ${plan.label}`;",                                # Papier-Trades: das Wort bleibt
        "`${EN ? 'Paper' : 'Papier'} · BTC · ${plan.label}${tf}`",
        ": [`${PT.now} · ${picture.market || 'BTC'} · ${PT.sides[picture.side]}`, PT.own];",
    ):
        assert text in script


def _library_marker_math() -> str:
    """The vendor file's functions xt, oi, ui, ci (candle gap to marker size and gap), lifted out verbatim."""
    lib = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/vendor/lightweight-charts-4.2.3.standalone.production.js").read_text(encoding="utf-8")
    parts = []
    for name, pattern in (
        ("xt", r"function xt\(t\)\{const i=Math\.ceil\(t\);return i%2==0\?i-1:i\}"),
        ("oi", r"function oi\(t,i\)\{return xt\(Math\.min\(Math\.max\(t,12\),30\)\*i\)\}"),
        ("ui", r"function ui\(t\)\{return function\(t\)\{const i=Math\.ceil\(t\);return i%2!=0\?i-1:i\}\(oi\(t,1\)\)\}"),
        ("ci", r"function ci\(t\)\{return Math\.max\(oi\(t,\.1\),3\)\}"),
    ):
        match = re.search(pattern, lib)
        assert match, f"{name} nicht mehr so in der Bibliothek"
        parts.append(match.group(0))
    return "\n".join(parts)


def _script_from_to(script: str, start: str, end_marker: str) -> str:
    start_at = script.index(start)
    return script[start_at:script.index(end_marker, start_at) + len(end_marker)]


def test_name_offset_follows_the_library_for_every_candle_gap():
    """Korrektur zu Runde 4 (PRUEFUNG3): nameOffset gegen die Funktionen xt, oi, ui, ci der mitgelieferten
    Bibliothek, mit node gerechnet: Kerzenabstand 3, 12, 20, 30, 50 px, Groessen 0,4 und 0,6, beide Richtungen."""
    script = _chart_script()
    out = _node(_library_marker_math() + "\n" + _script_from_to(script, "  const libXt = t =>", "\n    return above ? -(d + r + 0.6 * 12) : d + 2 * r + 0.6 * 12;\n  }")
                + """
const rows = [];
for (const gap of [3, 12, 20, 30, 50]) for (const size of [0.4, 0.6]) for (const above of [true, false]) {
  const d = ui(gap) * size, r = ci(gap), library = above ? -(d + r + 0.6 * 12) : d + 2 * r + 0.6 * 12;
  rows.push([gap, size, above, nameOffset(gap, size, above), library]);
}
console.log(JSON.stringify(rows));
""")
    rows = json.loads(out)
    assert [(g, s, a) for g, s, a, *_ in rows] == [(g, s, a) for g in (3, 12, 20, 30, 50) for s in (0.4, 0.6) for a in (True, False)]
    # ui(gap) is 10, 10, 18, 28, 28 (xt makes it odd, ui even; a small gap gives 10, not 12), ci(gap) is always 3.
    expected = {-14.2: ((3, 0.4, True), (12, 0.4, True)), 17.2: ((3, 0.4, False), (12, 0.4, False)),
                -16.2: ((3, 0.6, True), (12, 0.6, True)), 19.2: ((3, 0.6, False), (12, 0.6, False)),
                -17.4: ((20, 0.4, True),), 20.4: ((20, 0.4, False),), -21.0: ((20, 0.6, True),), 24.0: ((20, 0.6, False),),
                -21.4: ((30, 0.4, True), (50, 0.4, True)), 24.4: ((30, 0.4, False), (50, 0.4, False)),
                -27.0: ((30, 0.6, True), (50, 0.6, True)), 30.0: ((30, 0.6, False), (50, 0.6, False))}
    seen = {}
    for gap, size, above, offset, library in rows:
        assert offset == library, (gap, size, above, offset, library)      # exactly the library's number
        seen.setdefault(round(offset, 6), []).append((gap, size, above))
    assert {k: tuple(v) for k, v in seen.items()} == expected


def test_zoomed_in_names_on_one_height_count_as_covered():
    """Korrektur zu Runde 4, Beispiel aus PRUEFUNG3: 30 px Kerzenabstand, Groessen 0,6 und 0,4, Preis-y 121 und 100,
    gleiches x. Die echten Textmitten liegen 94,0 und 78,6 px, zu nah fuer 12 px Schrift und 4 px Abstand: nur ein
    Text bleibt. Mit den festen Werten aus Runde 4 (7,2 / 4,8 px) galten die beiden als getrennt."""
    script = _chart_script()
    rect = _script_from_to(script, "const w = nameCtx.measureText(m.marker.text).width;", "rects.push({ x: x - w / 2, y: mitte - 6, w, h: 12, m });")
    rule = _script_from_to(script, "function visibleTexts(rects, left, right, gap = 4) {", "\n  }\n")
    mine = _script_from_to(script, "  const libXt = t =>", "\n    return above ? -(d + r + 0.6 * 12) : d + 2 * r + 0.6 * 12;\n  }")
    out = _node(_library_marker_math() + "\n" + mine + "\n" + rule + """
const markers = [
  { price: 2, marker: { text: 'BTC 1h Structure BOS', size: 0.6, position: 'aboveBar' }, series: { priceToCoordinate: () => 121 } },
  { price: 1, marker: { text: 'BTC 1h Trend highs', size: 0.4, position: 'aboveBar' }, series: { priceToCoordinate: () => 100 } } ];
const scale = { timeToCoordinate: () => 200 }, nameCtx = { measureText: t => ({ width: t.length * 6 }) }, rects = [], barSpacing = 30;
for (const m of markers) {
  const x = scale.timeToCoordinate(m.marker.time), y = m.series.priceToCoordinate(m.price);
""" + rect + """
}
const stay = visibleTexts(rects, 0, 390);
const alt = [121, 100].map((y, i) => { const mitte = y - ([7.2, 4.8][i] + 3 + 0.6 * 12); return { x: 150, y: mitte - 6, w: 100, h: 12 }; });
console.log(JSON.stringify({ mitte: rects.map(r => r.y + 6), stay: stay.map(r => r.m.marker.text), alt: visibleTexts(alt, 0, 390).length }));
""")
    data = json.loads(out)
    assert [round(v, 6) for v in data["mitte"]] == [94.0, 78.6]
    assert data["stay"] == ["BTC 1h Structure BOS"]      # the first one, the name nearest to the price in the chart
    assert data["alt"] == 2
