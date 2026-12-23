"""Perp trades and open interest for the chart (Beirat 29.10.2026, F5): gapless, resumable, checked."""

from __future__ import annotations

import asyncio
import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard import perp_flow
from src.dashboard.app import DashboardState
from src.dashboard.footprint_data import bar_deltas, cvd_lines, footprint_bars, volume_profiles
from src.dashboard.perp_flow import BATCH, PerpFlow, oi_chart, open_interest, zscores

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
YESTERDAY_MS = int(datetime(2026, 10, 30, tzinfo=timezone.utc).timestamp() * 1000)
NOW_MS = int(NOW.timestamp() * 1000)


def make_trades(start_ms: int = YESTERDAY_MS - 600_000, end_ms: int = NOW_MS, every_ms: int = 60_000, first_id: int = 1000):
    """One trade a minute; every third one a seller, every 50th a big buyer order of two trades in the same ms."""
    trades, agg_id, ms = [], first_id, start_ms
    while ms < end_ms:
        price = 80_000.0 + (ms // 60_000) % 40 * 5
        seller = agg_id % 3 == 0
        trades.append({"a": agg_id, "p": str(price), "q": "0.5", "f": agg_id, "l": agg_id, "T": ms, "m": seller})
        agg_id += 1
        if agg_id % 50 == 0:
            for _ in range(2):
                trades.append({"a": agg_id, "p": str(price), "q": "1.0", "f": agg_id, "l": agg_id, "T": ms + 1, "m": False})
                agg_id += 1
        ms += every_ms
    return trades


class FakeBinance:
    def __init__(self, trades, missing=()):
        self.trades = [t for t in trades if t["a"] not in set(missing)]
        self.calls = []

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if path == "/fapi/v1/aggTrades" and "startTime" in params:
            start, end = int(params["startTime"]), int(params["endTime"])
            return [t for t in self.trades if start <= t["T"] <= end][:1]
        if path == "/fapi/v1/aggTrades":
            start = int(params["fromId"])
            return [t for t in self.trades if t["a"] >= start][: int(params["limit"])]
        if path == "/fapi/v1/klines":
            start, end = int(params["startTime"]), int(params["endTime"])
            rows = []
            for hour in range(start, end, 3_600_000):
                inside = [t for t in self.trades if hour <= t["T"] < hour + 3_600_000]
                volume = sum(float(t["q"]) for t in inside)
                buy = sum(float(t["q"]) for t in inside if not t["m"])
                rows.append([hour, "0", "0", "0", "0", f"{volume:.3f}", hour + 3_599_999, "0", len(inside), f"{buy:.3f}", "0", "0"])
            return rows
        raise AssertionError(path)


def collect(flow: PerpFlow) -> None:
    while flow.step() == BATCH:
        pass


def test_fresh_start_reads_from_yesterday_midnight_and_fills_the_footprint_store(tmp_path) -> None:
    trades = make_trades()
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    collect(flow)
    kept = [t for t in trades if t["T"] >= YESTERDAY_MS]
    store = flow.store()
    assert store["market"] == "perp" and sorted(store["days"]) == ["2026-10-30", "2026-10-31"]
    rows = [r for day in store["days"].values() for r in day]
    assert sum(r[2] + r[3] for r in rows) == pytest.approx(sum(float(t["q"]) for t in kept))
    assert sum(r[3] - r[2] for r in rows) == pytest.approx(sum(float(t["q"]) * (-1 if t["m"] else 1) for t in kept))
    # bid = seller aggressive (buyer is maker), as in MarketRepository.agg_trade_levels
    first = kept[0]
    row = next(r for r in store["days"]["2026-10-30"] if r[0] == first["T"] // 1000 // 300 * 300 and r[1] == float(first["p"]))
    assert (row[2] > 0) == bool(first["m"]) or row[3] > 0
    assert store["complete"] == {"2026-10-30": int(NOW.timestamp())}  # today is still running
    assert flow.health()["gaps"] == 0 and flow.next_id == trades[-1]["a"] + 1
    # Two trades of one taker order in the same ms: one bubble of 2 BTC (about 160,000 $).
    assert all(b[2] == pytest.approx(2.0) and b[3] == 1 for day in store["bubbles"].values() for b in day)
    assert store["bubbles"]["2026-10-30"]
    # The store works with the spot functions unchanged.
    assert [p["day"] for p in volume_profiles(store, NOW)] == ["2026-10-30", "2026-10-31"]
    times = list(range(int(NOW.timestamp()) - 6 * 1800, int(NOW.timestamp()), 1800))
    assert footprint_bars(store, times, 1800)["bars"]


def test_restart_goes_on_from_the_saved_id_without_gap_or_double_count(tmp_path) -> None:
    trades = make_trades()
    early = NOW - timedelta(hours=3)
    fake = FakeBinance([t for t in trades if t["T"] < early.timestamp() * 1000])
    flow = PerpFlow(tmp_path, fetch=fake, clock=lambda: early.timestamp())
    collect(flow)
    flow.save()
    saved_state = (tmp_path / "state.json").read_text()
    # More trades, saved day files, then a crash before state.json: the day file is ahead of the state.
    fake.trades = trades
    flow.clock = lambda: NOW.timestamp()
    collect(flow)
    flow.save()
    (tmp_path / "state.json").write_text(saved_state)

    again = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    again.load()
    assert again.next_id == json.loads(saved_state)["next_id"]
    collect(again)
    kept = [t for t in trades if t["T"] >= YESTERDAY_MS]
    rows = [r for day in again.store()["days"].values() for r in day]
    assert sum(r[2] + r[3] for r in rows) == pytest.approx(sum(float(t["q"]) for t in kept))
    assert again.health()["gaps"] == 0 and "2026-10-30" in again.complete_days()


def test_a_missing_id_is_counted_and_the_day_is_not_complete(tmp_path) -> None:
    trades = make_trades()
    hole = next(t["a"] for t in trades if t["T"] >= YESTERDAY_MS + 5 * 3_600_000)
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades, missing=[hole]), clock=lambda: NOW.timestamp())
    collect(flow)
    health = flow.health()
    assert health["gaps"] == 1 and health["last_gap"]["resume_id"] == hole + 1
    assert "2026-10-30" not in flow.complete_days()


def test_a_state_older_than_the_store_starts_fresh(tmp_path) -> None:
    trades = make_trades()
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    flow.next_id, flow.segments = 5, [[0, 1000]]
    flow.start_point()
    assert flow.next_id == next(t["a"] for t in trades if t["T"] >= YESTERDAY_MS)
    assert flow.gaps[-1]["reason"].startswith("Stand zu alt")


def test_hourly_check_against_binance_candles(tmp_path) -> None:
    trades = make_trades()
    fake = FakeBinance(trades)
    later = NOW + timedelta(minutes=5)  # the last full hour counts once the record reaches past its end
    flow = PerpFlow(tmp_path, fetch=fake, clock=lambda: later.timestamp())
    collect(flow)
    results = flow.check()
    assert len(results) == perp_flow.CHECK_HOURS and all(r["ok"] for r in results)
    assert flow.check() == []  # checked hours are not fetched again
    assert flow.health()["checks_ok"] == flow.health()["checks"] == perp_flow.CHECK_HOURS
    # A wrong record shows up.
    flow.checks = []
    key = "2026-10-31"
    first_cell = next(iter(flow.days[key]))
    flow.days[key][first_cell][1] += 3.0
    hour = first_cell[0] // 3600 * 3600
    flow.clock = lambda: hour + 3 * 3600 + 60
    assert any(not r["ok"] for r in flow.check())


def test_saved_files_are_gzip_json_per_day_and_old_days_move_to_the_archive(tmp_path) -> None:
    trades = make_trades()
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    collect(flow)
    flow.save()
    payload = json.loads(gzip.decompress((tmp_path / "perp-2026-10-30.json.gz").read_bytes()))
    assert payload["day"] == "2026-10-30" and payload["upto"] == flow.next_id and payload["rows"]
    flow.clock = lambda: (NOW + timedelta(days=perp_flow.DAYS_KEPT + 1)).timestamp()
    flow.prune()
    flow.save()
    assert not list(tmp_path.glob("perp-2026-10-30*"))
    # 04.11.2026: TIM's own history is never deleted, the day leaves only the chart's window
    archived = tmp_path / "archive" / "perp-2026-10-30.json.gz"
    assert json.loads(gzip.decompress(archived.read_bytes())) == payload
    # a restart loads only the chart's window, the archive stays untouched
    again = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=flow.clock)
    again.load()
    assert "2026-10-30" not in again.days and archived.exists()


def test_open_interest_hours_are_appended_once_to_the_archive(tmp_path) -> None:
    start = int((NOW - timedelta(hours=9)).timestamp())
    rows = [{"timestamp": (start + i * 3600) * 1000, "sumOpenInterest": str(90_000 + i), "sumOpenInterestValue": "7.2e9"}
            for i in range(10)]
    path = perp_flow.oi_archive_path(tmp_path)
    assert path.name == "oi-BTCUSDT-1h.jsonl"
    assert perp_flow.append_oi_archive(open_interest(lambda p, q: rows[:6], now=NOW), path) == 6
    assert perp_flow.append_oi_archive(open_interest(lambda p, q: rows, now=NOW), path) == 4
    assert perp_flow.append_oi_archive(open_interest(lambda p, q: rows, now=NOW), path) == 0
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [line["t"] for line in lines] == [start + i * 3600 for i in range(10)]
    assert lines[-1] == {"t": start + 9 * 3600, "oi": 90_009.0, "oi_usd": 7.2e9}


def test_zscore_uses_the_last_window_values() -> None:
    values = [10.0] * 9 + [20.0]
    scores = zscores(values, window=10)
    assert scores[:9] == [None] * 9 and scores[9] == pytest.approx(3.0)
    assert zscores([5.0] * 4, window=2) == [None, 0.0, 0.0, 0.0]


def test_open_interest_snapshot_and_chart_part() -> None:
    start = int((NOW - timedelta(hours=299)).timestamp())
    rows = [{"timestamp": (start + i * 3600) * 1000, "sumOpenInterest": str(90_000 + (i % 7) * 10), "sumOpenInterestValue": "7.2e9"}
            for i in range(300)]
    snapshot = open_interest(lambda path, params: rows, now=NOW)
    assert snapshot["window_hours"] == 180 and len(snapshot["points"]) == 300 and len(snapshot["z"]) == 300 - 179
    part = oi_chart(snapshot, int(NOW.timestamp()) - 10 * 3600, NOW)
    assert part and not part["stale"] and len(part["points"]) == 12 and part["last"] == snapshot["points"][-1][1]
    assert oi_chart(snapshot, int(NOW.timestamp()), NOW + timedelta(hours=4))["stale"]
    with pytest.raises(ValueError):
        open_interest(lambda path, params: {"code": -1}, now=NOW)


def _store(market: str, delta_per_bucket: float, start: datetime, hours: int) -> dict:
    rows = []
    for i in range(hours * 12):
        t = int(start.timestamp()) + i * 300
        rows.append([t, 80_000.0, 1.0, 1.0 + delta_per_bucket])
    day = start.date().isoformat()
    return {"symbol": "BTCUSDT", "market": market, "tick": 5.0, "bucket_seconds": 300, "days": {day: rows}, "complete": {}, "bubbles": {}}


def test_cvd_lines_start_together_and_add_up_the_bar_deltas() -> None:
    spot = _store("spot", 0.5, NOW - timedelta(hours=6), 6)
    perp = _store("perp", -2.0, NOW - timedelta(hours=3), 3)
    times = list(range(int((NOW - timedelta(hours=6)).timestamp()), int(NOW.timestamp()), 1800))
    assert bar_deltas(spot, times, 1800)[times[0]] == pytest.approx(6 * 0.5)
    lines = cvd_lines(spot, perp, times, 1800)
    assert lines["start"] == int((NOW - timedelta(hours=3)).timestamp()) and lines["note"] is None
    assert lines["spot"][0][0] == lines["perp"][0][0] == lines["start"]
    assert lines["spot"][-1][1] == pytest.approx(3 * 12 * 0.5) and lines["perp"][-1][1] == pytest.approx(-3 * 12 * 2.0)
    only_spot = cvd_lines(spot, None, times, 1800)
    assert only_spot["perp"] == [] and only_spot["note"].startswith("CVD nur Spot")
    assert cvd_lines(spot, perp, times, 60)["note"] == "CVD ab 5m."


def test_live_chart_switches_trades_between_spot_and_perp() -> None:
    from src.dashboard.chart_live import KlineCache, build_live_chart
    from tests.test_chart_live import fake_fetch

    now = datetime(2026, 10, 26, 21, 10, tzinfo=timezone.utc)
    spot = _store("spot", 0.5, now - timedelta(hours=10), 10)
    spot["source"] = "spot-quelle"
    perp = {**_store("perp", -2.0, now - timedelta(hours=10), 10), "source": perp_flow.SOURCE, "health": {"checks": 3, "checks_ok": 3, "gaps": 0}}
    spot_fetch = fake_fetch()

    def perp_fetch(symbol: str, interval: str, limit: int) -> list[dict]:  # perp a basis of 35 USDT below spot
        return [{**r, **{k: r[k] - 35.0 for k in ("open", "high", "low", "close")}} for r in spot_fetch(symbol, interval, limit)]

    common = {"cache": KlineCache(spot_fetch), "perp_cache": KlineCache(perp_fetch), "now": now, "footprint": spot, "perp": perp}
    default = build_live_chart("BTCUSDT", "30m", **common)
    assert default["markets"]["active"] == "spot" and default["markets"]["available"] == ["spot", "perp"]
    assert default["trade_source"] == "spot-quelle" and default["perp_health"]["checks_ok"] == 3
    assert default["cvd"]["spot"] and default["cvd"]["perp"] and {"cvd", "oi"} <= set(default["default_groups"])
    switched = build_live_chart("BTCUSDT", "30m", market="perp", **common)
    assert switched["markets"]["active"] == "perp" and switched["trade_source"] == perp_flow.SOURCE
    assert switched["footprint"]["bars"][-1]["delta"] < 0 < default["footprint"]["bars"][-1]["delta"]
    # Uzi 07.11.2026: perp cells sat ~35 USDT below the spot candles; with "Perp" the candles are perp too.
    assert default["candle_market"] == "spot" and switched["candle_market"] == "perp"
    assert [c["time"] for c in switched["candles"]] == [c["time"] for c in default["candles"]]
    assert switched["candles"][-1]["close"] == pytest.approx(default["candles"][-1]["close"] - 35.0)
    assert any(n.startswith("Kerzen, Footprint, Bubbles, Level, VP und TPO aus dem Perp") for n in switched["notes"])
    assert {b["time"] for b in switched["footprint"]["bars"]} <= {c["time"] for c in switched["candles"]}
    # Uzi 09.11.2026 (Mentor-Sicht): levels, value areas, TPO and VWAP follow the perp too; plans stay on spot.
    assert default["level_market"] == "spot" and switched["level_market"] == "perp"
    assert switched["level_source"].startswith("Binance-Perp-Klines") and switched["basis"] == pytest.approx(35.0)
    assert switched["plans_market"] == "spot" and "Spot liegt +35 USDT daneben" in " ".join(switched["notes"])
    from src.dashboard.public_en import english_chart_model
    public = english_chart_model(switched)
    assert any(n.endswith("(spot sits +35 USDT away).") for n in public["notes"]) and public["level_source"] == "Binance perp klines (display only)"
    journals = {"short": [{"id": "p1", "direction": "LONG", "status": "FILLED", "entry": 80_000.0, "stop": 79_500.0, "targets": [80_500.0],
                           "created_at": (now - timedelta(hours=2)).isoformat(), "filled_at": (now - timedelta(hours=1)).isoformat()}]}
    with_plans = build_live_chart("BTCUSDT", "30m", market="perp", plan_journals=journals, **common)
    assert with_plans["plans"] and all(p["label"].endswith("(Spot)") for p in with_plans["plans"])
    assert all(p["label"].endswith("(spot)") for p in english_chart_model(with_plans)["plans"])
    spot_levels = {d["label"]: d["price"] for d in default["drawings"] if d["group"] in ("day", "week") and "price" in d}
    perp_levels = {d["label"]: d["price"] for d in switched["drawings"] if d["group"] in ("day", "week") and "price" in d}
    shared = sorted(k for k in set(spot_levels) & set(perp_levels) if "High" in k or "Low" in k)
    assert shared and all(perp_levels[k] == pytest.approx(spot_levels[k] - 35.0) for k in shared)
    # value levels are candle estimates on a 50/100 USDT grid here: they follow the perp series, not spot
    values = [k for k in set(spot_levels) & set(perp_levels) if k not in shared]
    assert values and any(perp_levels[k] != spot_levels[k] for k in values)
    assert all(perp_levels[k] <= spot_levels[k] for k in values if k.startswith("1D"))
    assert switched["tpo"] and 0 <= default["tpo"][-1]["poc"] - switched["tpo"][-1]["poc"] <= 100
    assert switched["volume_profile"] and switched["trade_source"] == perp_flow.SOURCE

    def offline(symbol: str, interval: str, limit: int) -> list[dict]:
        raise OSError("no route")

    fallback = build_live_chart("BTCUSDT", "30m", market="perp", **{**common, "perp_cache": KlineCache(offline)})
    assert fallback["candle_market"] == "spot" and fallback["markets"]["active"] == "spot"
    assert fallback["trade_source"] == "spot-quelle" and any(n.startswith("Perp-Kerzen nicht erreichbar") for n in fallback["notes"])
    assert fallback["level_market"] == "spot" and "basis" not in fallback
    daily = build_live_chart("BTCUSDT", "1d", market="perp", **common)
    assert daily["candle_market"] == "spot"
    missing = build_live_chart("BTCUSDT", "30m", market="perp", cache=KlineCache(fake_fetch()), now=now, footprint=spot)
    assert missing["markets"]["active"] == "spot" and any(n.startswith("Perp-Trades noch nicht da") for n in missing["notes"])


def test_live_chart_carries_open_interest_for_btc_only() -> None:
    from src.dashboard.chart_live import KlineCache, build_live_chart
    from tests.test_chart_live import fake_fetch

    now = datetime(2026, 10, 26, 21, 10, tzinfo=timezone.utc)
    start = int((now - timedelta(hours=299)).timestamp())
    rows = [{"timestamp": (start + i * 3600) * 1000, "sumOpenInterest": str(90_000 + i), "sumOpenInterestValue": "7e9"} for i in range(300)]
    snapshot = open_interest(lambda path, params: rows, now=now)
    btc = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=now, open_interest=snapshot)
    assert btc["oi"] and btc["oi"]["points"] and btc["oi"]["last_z"] is not None
    eth = build_live_chart("ETHUSDT", "1h", cache=KlineCache(fake_fetch()), now=now, open_interest=snapshot)
    assert eth["oi"] is None
    old = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=now + timedelta(hours=4), open_interest=snapshot)
    assert old["oi"] is None


def test_runtime_loop_publishes_and_saves(tmp_path) -> None:
    trades = make_trades(start_ms=NOW_MS - 2 * 86_400_000)
    state = DashboardState()
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    oi_rows = [{"timestamp": NOW_MS - i * 3_600_000, "sumOpenInterest": "90000", "sumOpenInterestValue": "7e9"} for i in range(200)]

    async def go() -> None:
        stop = asyncio.Event()
        original = perp_flow.IDLE_SECONDS
        perp_flow.IDLE_SECONDS = 0.01
        try:
            task = asyncio.create_task(perp_flow.run(state, stop, flow=flow, oi_fetch=lambda path, params: oi_rows))
            for _ in range(500):
                await asyncio.sleep(0.01)
                if state.perp_flow.get("days") and state.open_interest:
                    break
            stop.set()
            await asyncio.wait_for(task, 5)
        finally:
            perp_flow.IDLE_SECONDS = original

    asyncio.run(go())
    assert state.perp_flow["market"] == "perp" and state.perp_flow["days"]
    assert state.open_interest["points"] and (tmp_path / "state.json").exists()
    assert len((tmp_path / "oi-BTCUSDT-1h.jsonl").read_text().splitlines()) == 200


def test_hourly_check_allows_an_order_running_over_the_hour_boundary(tmp_path) -> None:
    """30.10.2026: aggTrade 3501682595 (1.713 BTC buy) had fills from 03:29:59.986 to 03:30:00.052.

    The aggTrade (and Binance's archive) put it all in the earlier candle, Binance's candle splits it.
    The check must call both hours ok when the difference is such an order, and still fail otherwise."""
    trades = make_trades()
    boundary_ms = int(datetime(2026, 10, 31, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    big_id = max(t["a"] for t in trades) + 1
    # one buyer order of 3 fills, first fill 14 ms before 10:00, stored with the first fill's time
    trades.append({"a": big_id, "p": "80000", "q": "1.5", "f": 900, "l": 902, "T": boundary_ms - 14, "m": False})
    trades.sort(key=lambda t: t["T"])
    for new_id, t in enumerate(trades, start=1000):
        t["a"] = new_id

    class SplitCandles(FakeBinance):
        def __call__(self, path, params):
            rows = super().__call__(path, params)
            if path == "/fapi/v1/klines":
                for row in rows:  # Binance: 0.6 BTC of the order filled after 10:00
                    if row[0] == boundary_ms - 3_600_000:
                        row[5], row[9] = f"{float(row[5]) - 0.6:.3f}", f"{float(row[9]) - 0.6:.3f}"
                    if row[0] == boundary_ms:
                        row[5], row[9] = f"{float(row[5]) + 0.6:.3f}", f"{float(row[9]) + 0.6:.3f}"
            return rows

    later = NOW + timedelta(minutes=5)
    flow = PerpFlow(tmp_path, fetch=SplitCandles(trades), clock=lambda: later.timestamp())
    collect(flow)
    assert flow.edges[boundary_ms // 1000] == [1.5, 0.0]
    results = {r["hour"]: r for r in flow.check()}
    before, after = (datetime.fromtimestamp(t / 1000, tz=timezone.utc).isoformat() for t in (boundary_ms - 3_600_000, boundary_ms))
    assert results[before]["ok"] and results[after]["ok"]
    assert results[before]["edge"] == results[after]["edge"] == 1.5
    assert flow.health()["failed_hours"] == []
    # the edge survives a restart (state.json)
    flow.save()
    again = PerpFlow(tmp_path, fetch=SplitCandles(trades), clock=flow.clock)
    again.load()
    assert again.edges == flow.edges
    # a difference larger than the order, or on the wrong side, still fails
    flow.checks = []
    flow.edges[boundary_ms // 1000] = [0.0, 1.5]  # seller order: Binance's delta would move the other way
    flagged = {r["hour"]: r for r in flow.check()}
    assert not flagged[before]["ok"] and not flagged[after]["ok"]
    assert before in flow.health()["failed_hours"]


def test_single_fill_trades_near_the_boundary_do_not_widen_the_check(tmp_path) -> None:
    trades = make_trades()
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: (NOW + timedelta(minutes=5)).timestamp())
    collect(flow)
    assert flow.edges == {}  # make_trades has f == l everywhere


def test_bybit_open_interest_snapshot_sorted_oldest_first() -> None:
    from src.dashboard.perp_flow import open_interest_bybit

    start = int((NOW - timedelta(hours=199)).timestamp())
    rows = [{"openInterest": str(50_000 + i), "timestamp": str((start + i * 3600) * 1000)} for i in range(200)]
    rows.reverse()  # Bybit answers newest first
    answer = {"retCode": 0, "retMsg": "OK", "result": {"category": "linear", "symbol": "BTCUSDT", "list": rows, "nextPageCursor": ""}}
    calls = []
    snapshot = open_interest_bybit(lambda path, params: calls.append((path, dict(params))) or answer, now=NOW)
    assert calls == [("/v5/market/open-interest", {"category": "linear", "symbol": "BTCUSDT", "intervalTime": "1h", "limit": "200"})]
    assert snapshot["venue"] == "bybit" and snapshot["points"][0][0] == start and snapshot["points"][-1][1] == 50_199
    assert snapshot["points"][0][2] is None and len(snapshot["z"]) == 200 - 179 and "Bybit" in snapshot["source"]
    with pytest.raises(ValueError):
        open_interest_bybit(lambda path, params: {"retCode": 10001, "retMsg": "params error"}, now=NOW)


def test_second_venue_is_published_apart_and_merged_for_the_chart() -> None:
    from types import SimpleNamespace

    from src.dashboard.perp_flow import chart_inputs, oi_archive_path, oi_chart, publish

    start = int((NOW - timedelta(hours=299)).timestamp())
    rows = [{"timestamp": (start + i * 3600) * 1000, "sumOpenInterest": str(90_000), "sumOpenInterestValue": "7e9"} for i in range(300)]
    binance = open_interest(lambda path, params: rows, now=NOW)
    bybit = {"symbol": "BTCUSDT", "venue": "bybit", "period": "1h", "window_hours": 180, "source": "Bybit", "as_of": NOW.isoformat(),
             "points": [[start + i * 3600, 40_000.0, None] for i in range(300)], "z": []}
    state = SimpleNamespace(perp_flows={}, open_interests={}, perp_flow={}, open_interest={})
    publish(state, "BTCUSDT", oi=binance)
    publish(state, "BTCUSDT", oi=bybit, venue="bybit")
    assert set(state.open_interests) == {"BTCUSDT", "BTCUSDT@bybit"} and state.open_interest is binance
    _, merged = chart_inputs(state, "BTCUSDT")
    assert merged["venue"] == "binance" and merged["venues"]["bybit"] is bybit
    part = oi_chart(merged, int(NOW.timestamp()) - 10 * 3600, NOW)
    assert [v["venue"] for v in part["venues"]] == ["binance", "bybit"] and part["total_last"] == 130_000
    assert len(part["venues"][1]["points"]) == 12 and part["last"] == 90_000
    stale = dict(merged, venues={"bybit": dict(bybit, as_of=(NOW - timedelta(hours=4)).isoformat())})
    assert [v["venue"] for v in oi_chart(stale, int(NOW.timestamp()) - 10 * 3600, NOW)["venues"]] == ["binance"]
    _, fallback = chart_inputs(SimpleNamespace(perp_flows={}, open_interests={"BTCUSDT@bybit": bybit}, perp_flow={}, open_interest=binance), None)
    assert fallback["venues"]["bybit"] is bybit
    assert oi_archive_path("data/perp_flow", "BTCUSDT", "bybit").name == "oi-BTCUSDT-bybit-1h.jsonl"
    assert oi_archive_path("data/perp_flow", "BTCUSDT").name == "oi-BTCUSDT-1h.jsonl"


def test_trades_without_a_real_bool_side_go_on_neither_side(tmp_path) -> None:
    """Paket B (#372): bool("false") is True and bool(None) is False; both must stay unknown, not seller or buyer."""
    trades = make_trades(start_ms=NOW_MS - 600_000)
    for row, bad in zip(trades[:3], (None, "false", 1)):
        row["m"] = bad
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    collect(flow)
    good = [t for t in trades if isinstance(t["m"], bool)]
    rows = [r for day in flow.store()["days"].values() for r in day]
    assert sum(r[2] + r[3] for r in rows) == pytest.approx(sum(float(t["q"]) for t in good))
    assert sum(r[3] - r[2] for r in rows) == pytest.approx(sum(float(t["q"]) * (-1 if t["m"] else 1) for t in good))
    assert flow.unknown_side == 3 and flow.health()["unknown_side"] == 3 and flow.health()["gaps"] == 0
    assert flow.next_id == trades[-1]["a"] + 1


def test_unknown_side_count_survives_a_restart(tmp_path) -> None:
    """Codex #376: the count is persisted and a restart neither loses it nor books the trades on a side."""
    trades = make_trades(start_ms=NOW_MS - 600_000)
    trades[0]["m"] = None
    flow = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    collect(flow)
    rows_before = {k: [list(r) for r in v] for k, v in flow.store()["days"].items()}
    again = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    collect(again)
    assert again.unknown_side == 1 and again.health()["unknown_side"] == 1
    assert {k: [list(r) for r in v] for k, v in again.store()["days"].items()} == rows_before


def test_perp_keeps_one_minute_rows_of_the_last_day_across_a_restart(tmp_path) -> None:
    """Uzi 11.12.2026 "go 1m": perp footprint on 1m from 1-minute rows, saved and resumed without double count."""
    trades = make_trades()
    early = NOW - timedelta(hours=3)
    fake = FakeBinance([t for t in trades if t["T"] < early.timestamp() * 1000])
    flow = PerpFlow(tmp_path, fetch=fake, clock=lambda: early.timestamp())
    collect(flow)
    flow.save()
    assert (tmp_path / perp_flow.FINE_NAME).exists()

    again = PerpFlow(tmp_path, fetch=FakeBinance(trades), clock=lambda: NOW.timestamp())
    again.load()
    again.next_id = trades[0]["a"]  # read everything again: trades already in the saved files must not count twice
    collect(again)
    store = again.store()
    day_ago = NOW.timestamp() - 24 * 3600
    recent = [t for t in trades if t["T"] >= YESTERDAY_MS and t["T"] // 1000 // 60 * 60 >= day_ago]
    assert store["fine_seconds"] == 60 and min(r[0] for r in store["fine"]) >= day_ago
    assert sum(r[2] + r[3] for r in store["fine"]) == pytest.approx(sum(float(t["q"]) for t in recent))
    times = list(range(int(NOW.timestamp()) - 120 * 60, int(NOW.timestamp()), 60))
    bars = footprint_bars(store, times, 60)["bars"]
    assert len(bars) == 120 and all(b["total"] > 0 for b in bars)
    assert sum(bar_deltas(store, times, 60).values()) == pytest.approx(
        sum(float(t["q"]) * (-1 if t["m"] else 1) for t in trades if times[0] <= t["T"] / 1000 < times[-1] + 60))


def test_a_hole_in_the_trades_is_a_gap_in_the_cvd() -> None:
    spot = _store("spot", 0.5, NOW - timedelta(hours=3), 3)
    times = list(range(int((NOW - timedelta(hours=3)).timestamp()), int(NOW.timestamp()), 1800))
    day = next(iter(spot["days"]))
    spot["days"][day] = [r for r in spot["days"][day] if not times[2] <= r[0] < times[3]]
    line = cvd_lines(spot, None, times, 1800)["spot"]
    assert [t for t, _ in line] == times[:2] + times[3:]
    assert line[2][1] - line[1][1] == pytest.approx(3.0)  # the next candle shows its own delta only
