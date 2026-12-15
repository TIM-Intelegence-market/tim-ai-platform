"""Orderbuch live am Chart-Rand (src/dashboard/depth_profile.py, Uzi 06.12.2026): Zeilen, Mauern, Cache, Fehler."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from src.dashboard import depth_profile as dp


def book(bids, asks):
    return {"lastUpdateId": 1, "bids": [[str(p), str(q)] for p, q in bids], "asks": [[str(p), str(q)] for p, q in asks]}


def test_row_step_is_a_nice_number():
    assert dp.row_step(90_000) == 10.0
    assert dp.row_step(3_100) == 0.5
    assert dp.row_step(140) == 0.02
    assert dp.row_step(0) == 1.0 and dp.row_step(float("nan")) == 1.0


def test_profile_rows_sides_and_walls():
    view = dp.profile(book([(90_005.5, 1.0), (90_001.0, 2.0), (89_990.0, 7.0), (89_950.0, 0.5)],
                           [(90_006.0, 0.5), (90_009.9, 1.5), (90_030.0, 9.0)]), "BTCUSDT", "perp")
    assert view["step"] == 10.0 and view["market"] == "perp"
    # Bids floored, asks ceiled: the best bid row (90000) and the best ask row (90010) never meet.
    assert view["bids"][0] == [90_000.0, 3.0]
    assert view["asks"][0] == [90_010.0, 2.0]
    assert [r[0] for r in view["bids"]] == sorted((r[0] for r in view["bids"]), reverse=True)
    assert [r[0] for r in view["asks"]] == sorted(r[0] for r in view["asks"])
    assert view["max_qty"] == 9.0
    assert {"side": "ask", "price": 90_030.0, "qty": 9.0, "usd": 810_270.0} in view["walls"]
    assert {(w["side"], w["price"]) for w in view["walls"]} >= {("bid", 89_990.0), ("ask", 90_030.0)}
    assert 90_000 < view["mid"] < 90_010


def test_profile_ignores_bad_rows_and_reports_an_empty_book():
    view = dp.profile({"bids": [["x", "1"], ["100", "-1"]], "asks": []}, "BTCUSDT", "spot")
    assert view["bids"] == [] and view["max_qty"] is None and view["note"]


def test_cache_reuses_the_book_and_pauses_after_a_failure(monkeypatch):
    calls = []

    def fetch(symbol, market, limit=1000):
        calls.append((symbol, market))
        return book([(100.0, 1.0)], [(100.2, 2.0)])

    cache = dp.DepthCache(fetch)
    first = cache.get("BTCUSDT", "perp")
    again = cache.get("BTCUSDT", "perp")
    assert first["asks"] and again == first and calls == [("BTCUSDT", "perp")]
    # Unknown symbols fall back to BTC, XMR has only the perp.
    cache.get("DOGEUSDT", "spot")
    cache.get("XMRUSDT", "spot")
    assert calls[1:] == [("BTCUSDT", "spot"), ("XMRUSDT", "perp")]

    def broken(symbol, market, limit=1000):
        calls.append("broken")
        raise OSError("down")

    failing = dp.DepthCache(broken)
    out = failing.get("ETHUSDT", "spot")
    assert out["bids"] == [] and "nicht erreichbar" in out["note"]
    failing.get("ETHUSDT", "spot")
    assert calls.count("broken") == 1  # second ask inside the pause: no new request


def test_fetch_rejects_unknown_symbols():
    with pytest.raises(ValueError):
        dp.fetch_depth("NDX", "spot")


def test_public_server_allows_the_depth_api_without_plans():
    from src.dashboard import public_server

    assert public_server.QUERY_KEYS["/api/chart/depth"] == ("symbol", "market", "tf")
    assert "/api/chart/depth" not in public_server.PLAN_PATHS
    assert public_server.clean_query("/api/chart/depth", {"symbol": ["BTCUSDT"], "market": ["perp"], "tf": ["4h"], "x": ["1"]}) == {"symbol": "BTCUSDT", "market": "perp", "tf": "4h"}


def test_render_api_returns_the_depth_view(monkeypatch):
    from src.dashboard import public_server

    monkeypatch.setattr(dp, "CACHE", dp.DepthCache(lambda s, m, limit=1000: book([(100.0, 1.0)], [(100.2, 2.0)])))
    payload = json.loads(public_server.PublicDashboardServer.render_api(object(), "/api/chart/depth", {"symbol": "SOLUSDT", "market": "spot"}))
    assert payload["symbol"] == "SOLUSDT" and payload["asks"] and payload["bids"]


def test_chart_script_draws_tape_and_depth_layers():
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "fetch(`/api/chart/depth?symbol=" in script
    assert "tape.visible = groups.has('tape');" in script and "depth.visible = depthOn;" in script
    assert "id: 'tim:tape', name: L.tape, symbol: 'BTCUSDT', tf: '1m', market: 'perp', clean: true, groups: ['bubbles', 'tape', 'depth', 'plans_lagebild', 'plans_gehirn']" in script


def test_crossed_or_locked_book_is_not_drawn():
    for bid, ask in ((101.0, 100.0), (100.0, 100.0)):
        view = dp.profile(book([(bid, 1.0)], [(ask, 1.0)]), "BTCUSDT", "perp")
        assert view["bids"] == [] and view["asks"] == [] and view["max_qty"] is None and "ungültig" in view["note"]


def test_parallel_misses_fetch_once():
    """Codex P27: twelve visitors at once on an empty cache must cost one exchange request, not twelve."""
    import threading
    import time as clock

    calls = []

    def slow(symbol, market, limit=1000):
        calls.append(symbol)
        clock.sleep(0.05)
        return book([(100.0, 1.0)], [(100.2, 2.0)])

    cache = dp.DepthCache(slow)
    start = threading.Barrier(12)
    results = []

    def visit():
        start.wait()
        results.append(cache.get("BTCUSDT", "perp"))

    threads = [threading.Thread(target=visit) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and len(results) == 12 and all(r["asks"] for r in results)


def test_parallel_misses_after_a_failure_wait_for_the_pause():
    import threading

    calls = []

    def broken(symbol, market, limit=1000):
        calls.append(symbol)
        raise OSError("down")

    cache = dp.DepthCache(broken)
    threads = [threading.Thread(target=cache.get, args=("BTCUSDT", "spot")) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_long_views_read_the_deep_book_with_coarser_rows():
    """Uzi 06.12.2026: the order book on 4h. The perp book has at most 1000 levels, so 1h and up read 5000 spot levels."""
    assert dp.plan("BTCUSDT", "perp", "1m") == ("spot", 5000, 0.0001, dp.DEEP_TTL)
    assert dp.plan("BTCUSDT", "perp", "15m") == ("spot", 5000, 0.0002, dp.DEEP_TTL)
    assert dp.plan("BTCUSDT", "spot", "5m") == ("spot", 5000, 0.0001, dp.DEEP_TTL)
    assert dp.plan("XMRUSDT", "perp", "1m") == ("perp", 1000, 0.0001, dp.TTL)
    assert dp.plan("BTCUSDT", "perp", "4h") == ("spot", 5000, 0.001, dp.DEEP_TTL)
    assert dp.plan("XMRUSDT", "spot", "4h")[:2] == ("perp", 1000)  # no XMR spot market
    calls = []

    def fetch(symbol, market, limit=1000):
        calls.append((market, limit))
        return book([(46_000.0 - i * 7, 1.0 + (i == 40) * 50) for i in range(300)], [(46_001.0 + i * 7, 1.0) for i in range(300)])

    view = dp.DepthCache(fetch).get("BTCUSDT", "perp", "4h")
    assert calls == [("spot", 5000)] and view["market"] == "spot" and view["step"] == 50.0
    assert view["median_qty"] and view["max_qty"] >= 50


def test_views_share_one_raw_book_and_stay_under_the_weight_budget():
    """Codex P30: 1h and 4h read the same deep book; one request serves both, and all requests stay under the budget."""
    calls = []

    def fetch(symbol, market, limit=1000):
        calls.append((symbol, market, limit))
        return book([(46_000.0 - i * 7, 1.0) for i in range(300)], [(46_001.0 + i * 7, 1.0) for i in range(300)])

    cache = dp.DepthCache(fetch)
    one, four = cache.get("BTCUSDT", "perp", "1h"), cache.get("BTCUSDT", "perp", "4h")
    assert calls == [("BTCUSDT", "spot", 5000)] and one["step"] == four["step"] == 50.0
    assert one["as_of"] == four["as_of"]
    assert dp.weight("spot", 5000) == 250 and dp.weight("spot", 1000) == 50 and dp.weight("perp", 1000) == 20
    # Every symbol on 4h and 1m: the deep books cost 250 each, the budget stops the rest within the minute.
    for symbol in dp.SYMBOLS:
        for tf in ("4h", "1m"):
            cache.get(symbol, "perp", tf)
    for market in ("spot", "perp"):
        assert sum(dp.weight(m, limit) for _, m, limit in calls if m == market) <= dp.WEIGHT_BUDGET[market]
    assert len(calls) == 5  # 1m and 4h share one deep spot book per symbol; XMR has only the perp book
    # A full minute budget: no request, a clear note instead.
    full = dp.DepthCache(fetch)
    full.spent["spot"].append((dp.time.monotonic(), dp.WEIGHT_BUDGET["spot"]))
    before = len(calls)
    blocked = full.get("ETHUSDT", "perp", "4h")
    assert len(calls) == before and blocked["bids"] == [] and "Abrufgrenze" in blocked["note"]


def test_one_visitor_with_two_charts_never_hits_the_limit(monkeypatch):
    """Codex P30 critic: BTC 4h + ETH 5m, polled every 5 s for two minutes, must never see "Abrufgrenze"."""
    clock = [1000.0]
    monkeypatch.setattr(dp.time, "monotonic", lambda: clock[0])
    cache = dp.DepthCache(lambda symbol, market, limit=1000: book([(100.0, 1.0)], [(100.2, 2.0)]))
    notes = []
    for _ in range(24):
        for symbol, tf in (("BTCUSDT", "4h"), ("ETHUSDT", "5m")):
            notes.append(cache.get(symbol, "spot", tf)["note"] or "")
        clock[0] += 5.0
    assert not [n for n in notes if "Abrufgrenze" in n]


def test_a_hanging_book_does_not_block_another_book():
    """Codex P30 critic: the network call must not hold the lock other books need."""
    entered, release = threading.Event(), threading.Event()

    def fetch(symbol, market, limit=1000):
        if symbol == "BTCUSDT":
            entered.set()
            release.wait(5)
        return book([(100.0, 1.0)], [(100.2, 2.0)])

    cache = dp.DepthCache(fetch)
    slow = threading.Thread(target=cache.get, args=("BTCUSDT", "perp", "1m"))
    slow.start()
    assert entered.wait(2)
    started = time.monotonic()
    view = cache.get("ETHUSDT", "perp", "1m")
    assert time.monotonic() - started < 1 and view["bids"]
    release.set()
    slow.join(5)


def test_a_success_does_not_clear_a_newer_failure_pause():
    """Codex P30: BTC is in flight, ETH fails, BTC then succeeds: the pause from ETH's failure must stay."""
    entered, release = threading.Event(), threading.Event()
    calls = []

    def fetch(symbol, market, limit=1000):
        calls.append(symbol)
        if symbol == "BTCUSDT":
            entered.set()
            release.wait(5)
            return book([(100.0, 1.0)], [(100.2, 2.0)])
        raise OSError("down")

    cache = dp.DepthCache(fetch)
    slow = threading.Thread(target=cache.get, args=("BTCUSDT", "perp", "1m"))
    slow.start()
    assert entered.wait(2)
    assert "nicht erreichbar" in cache.get("ETHUSDT", "perp", "1m")["note"]
    release.set()
    slow.join(5)
    assert cache.failed_at is not None
    paused = cache.get("SOLUSDT", "perp", "1m")
    assert "SOLUSDT" not in calls and "Kürze" in paused["note"]


def test_chart_labels_the_strongest_orders_on_each_side():
    """Codex P30: the labels go to the strongest rows per side, so one side never takes them all."""
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "for (const w of book.important || [])" in script  # walls from the server, both sides
    assert "l.at = Math.max(l.want, last + DEPTH.gap, 8)" in script  # labels pushed apart, not on top of each other
    assert "const y = price => depth.series.priceToCoordinate(price + shift);" in script  # spot book moved to perp


def test_walls_count_against_their_neighbours_and_merge_touching_rows():
    """Uzi 07.12.2026 "kalibrierte Genauigkeit": a wall is big against the rows around it, not against the whole book."""
    step = 10.0
    rows = [[47_000.0 + i * step, 1.0] for i in range(1, 120)]
    rows[9][1] = 30.0   # 47 100: a wall of two touching rows
    rows[10][1] = 20.0  # 47 110
    rows[59][1] = 6.0   # 47 600: big against 1.0 neighbours, but also clearly above the side's top tenth
    walls = dp.find_walls(rows, step, "ask")
    assert walls[0]["low"] == 47_100.0 and walls[0]["high"] == 47_110.0 and walls[0]["qty"] == 50.0
    assert walls[0]["peak"] == 47_100.0 and walls[0]["x"] == 30.0
    assert [w["peak"] for w in walls] == [47_100.0, 47_600.0]
    # A thin book far out: 2.0 among 0.5 rows is big there, a 2.0 among 2.0 rows is not.
    far = [[47_000.0 + i * step, 2.0 if i < 60 else 0.5] for i in range(1, 120)]
    far[100][1] = 2.0
    assert [w["peak"] for w in dp.find_walls(far, step, "ask")] == [48_010.0]
    assert dp.find_walls([], step, "bid") == []


def test_wall_clock_keeps_standing_time_and_restarts_pulled_walls():
    clock = dp.WallClock()
    wall = {"side": "bid", "low": 100.0, "high": 110.0, "peak": 100.0, "qty": 50.0, "usd": 5000.0, "x": 9.0}
    first = clock.update("k", [wall], 1000.0, 10.0)
    assert first[0]["standing_s"] == 0 and first[0]["from_start"] and not first[0]["confirmed"]
    later = clock.update("k", [{**wall, "low": 110.0, "high": 120.0, "qty": 40.0}], 1090.0, 10.0)
    assert later[0]["standing_s"] == 90 and later[0]["confirmed"] and later[0]["from_start"]
    shrunk = clock.update("k", [{**wall, "qty": 10.0}], 1120.0, 10.0)  # under half its biggest size: pulled
    assert shrunk[0]["standing_s"] == 0 and not shrunk[0]["from_start"]
    again = clock.update("k", [wall], 1120.0 + dp.FORGET_S + 1, 10.0)  # nobody watched: unknown again
    assert again[0]["standing_s"] == 0 and again[0]["from_start"]


def test_spot_book_on_a_perp_chart_is_moved_to_the_perp_price_and_says_where_it_ends():
    """Measured 07.12.2026: perp 18 to 29 USDT under spot, so a spot wall drawn at its spot price sat two rows off."""
    raw = book([(46_000.0 - i * 7, 1.0) for i in range(300)], [(46_001.0 + i * 7, 1.0) for i in range(300)])
    cache = dp.DepthCache(lambda s, m, limit=1000: raw, ticker=lambda s: 45_975.5)
    view = cache.get("BTCUSDT", "perp", "15m")
    assert view["market"] == "spot" and view["chart_market"] == "perp"
    assert view["shift"] == pytest.approx(45_975.5 - view["mid"])
    assert view["low"] == view["bids"][-1][0] and view["high"] == view["asks"][-1][0]
    spot = dp.DepthCache(lambda s, m, limit=1000: raw, ticker=lambda s: 45_975.5).get("BTCUSDT", "spot", "15m")
    assert spot["shift"] == 0.0  # a spot chart keeps spot prices
    broken = dp.DepthCache(lambda s, m, limit=1000: raw, ticker=lambda s: 1.0).get("BTCUSDT", "perp", "15m")
    assert broken["shift"] == 0.0  # an implausible perp price is ignored


ASK = {"side": "ask", "low": 200.0, "high": 210.0, "peak": 200.0, "qty": 50.0, "usd": 10000.0, "x": 9.0}


def gone_after(mid, rows_ask, wall=ASK, step=10.0):
    """A standing ask wall at 200..210 seen for 90 s, then missing from the walls of the next read."""
    clock = dp.WallClock()
    clock.update("k", [wall], 1000.0, step, mid=150.0, rows={"ask": [[200.0, 50.0], [400.0, 1.0]], "bid": []})
    clock.update("k", [wall], 1090.0, step, mid=150.0, rows={"ask": [[200.0, 50.0], [400.0, 1.0]], "bid": []})
    clock.update("k", [], 1100.0, step, mid=mid, rows={"ask": rows_ask, "bid": []})
    return clock.gone("k")


def test_a_wall_pulled_just_before_the_price_came_is_marked_pulled():
    gone = gone_after(180.0, [[190.0, 1.0], [200.0, 2.0], [400.0, 1.0]])  # two rows away, almost nothing left
    assert [g["kind"] for g in gone] == ["pulled"]
    assert gone[0]["stood_s"] == 90 and gone[0]["ago_s"] == 0 and gone[0]["qty"] == 50.0


def test_a_wall_the_price_reached_is_marked_eaten_and_a_far_one_vanished():
    assert [g["kind"] for g in gone_after(205.0, [[210.0, 1.0], [400.0, 1.0]])] == ["eaten"]
    assert [g["kind"] for g in gone_after(100.0, [[110.0, 1.0], [400.0, 1.0]])] == ["vanished"]


def test_a_wall_still_in_the_book_or_beyond_the_read_rows_is_not_gone():
    # it only dropped out of the top list: its rows still hold more than half
    assert gone_after(180.0, [[190.0, 1.0], [200.0, 30.0], [400.0, 1.0]]) == []
    # the price moved and the book read now ends below the wall: nothing is known there
    assert gone_after(100.0, [[110.0, 1.0], [150.0, 1.0]]) == []


def test_young_walls_are_not_counted_and_old_marks_expire():
    clock = dp.WallClock()
    clock.update("k", [ASK], 1000.0, 10.0, mid=150.0, rows={"ask": [[200.0, 50.0], [400.0, 1.0]], "bid": []})
    clock.update("k", [], 1030.0, 10.0, mid=180.0, rows={"ask": [[400.0, 1.0]], "bid": []})  # stood only 0 s seen
    assert clock.gone("k") == []
    gone = gone_after(180.0, [[400.0, 1.0]])
    assert len(gone) == 1
    clock = dp.WallClock()
    rows = {"ask": [[200.0, 50.0], [400.0, 1.0]], "bid": []}
    clock.update("k", [ASK], 1000.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [ASK], 1090.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [], 1100.0, 10.0, mid=180.0, rows={"ask": [[400.0, 1.0]], "bid": []})
    t = 1100.0
    while t < 1100.0 + dp.GONE_KEEP_S + 100:  # someone keeps watching, nothing new vanishes
        t += 200.0
        clock.update("k", [], t, 10.0, mid=180.0, rows={"ask": [[400.0, 1.0]], "bid": []})
    assert clock.gone("k") == []


def test_bid_walls_mirror_ask_walls():
    bid = {"side": "bid", "low": 90.0, "high": 100.0, "peak": 100.0, "qty": 50.0, "usd": 5000.0, "x": 9.0}
    clock = dp.WallClock()
    rows = {"bid": [[100.0, 50.0], [10.0, 1.0]], "ask": []}
    clock.update("k", [bid], 1000.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [bid], 1090.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [], 1100.0, 10.0, mid=120.0, rows={"bid": [[110.0, 1.0], [10.0, 1.0]], "ask": []})
    assert [g["kind"] for g in clock.gone("k")] == ["pulled"]


def test_cache_hands_vanished_walls_to_the_chart():
    out = dp.profile(book([(99, 1)], [(101, 1)]), "BTCUSDT", "spot")
    assert out["gone"] == []


def test_chart_script_draws_vanished_walls():
    script = Path("src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "book.gone" in script and "weggezogen" in script and "gefressen" in script
