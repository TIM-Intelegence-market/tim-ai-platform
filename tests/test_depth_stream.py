"""Live-Orderbuch per Strom (src/dashboard/depth_stream.py, Uzi 10.12.2026 "go strom bau"): Abgleich, Umsatz, Wände."""
from __future__ import annotations

from src.dashboard import depth_profile as dp
from src.dashboard import depth_stream as ds


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def ev(U, u, bids=(), asks=()):
    return {"e": "depthUpdate", "s": "BTCUSDT", "U": U, "u": u, "b": [list(x) for x in bids], "a": [list(x) for x in asks]}


def snap(bids, asks, last=100):
    return {"lastUpdateId": last, "bids": [list(x) for x in bids], "asks": [list(x) for x in asks]}


def test_spot_sync_follows_the_binance_spot_rules():
    s = ds.SpotDepthSync()
    assert s.on_event(ev(95, 99)) == "buffered"
    s.on_event(ev(100, 102, bids=[("99", "2")]))
    s.on_snapshot(snap([("99", "1")], [("101", "1")], last=100))
    assert s.valid and s.last_u == 102  # 95..99 dropped (u <= L), 100..102 bridges L+1
    assert s.on_event(ev(103, 105, asks=[("101", "0")])) == "applied"
    assert s.on_event(ev(107, 108)) == "gap" and not s.valid  # 106 missing


def test_stream_book_is_used_only_while_valid_and_fresh():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    assert st.book() is None
    st.feed(ev(101, 101, bids=[("99", "1")]))
    st.on_snapshot(snap([("99", "1")], [("101", "1")], last=100))
    got = st.book()
    assert got is not None and got[1]["bids"] == [[99.0, 1.0]] and got[1]["asks"] == [[101.0, 1.0]]
    clock.t += ds.FRESH_S + 1
    assert st.book() is None
    st.lost()
    assert st.book() is None and st.counts["reconnects"] == 1


def test_trades_count_by_price_and_time():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    st.feed({"e": "aggTrade", "s": "BTCUSDT", "p": "200", "q": "3"})
    clock.t += 10
    st.feed({"e": "aggTrade", "s": "BTCUSDT", "p": "205", "q": "4"})
    st.feed({"e": "aggTrade", "s": "ETHUSDT", "p": "205", "q": "99"})
    assert st.trades.qty(195, 210, 0) == 7
    assert st.trades.qty(195, 210, 1005) == 4


ASK = {"side": "ask", "low": 200.0, "high": 210.0, "peak": 200.0, "qty": 50.0, "usd": 10000.0, "x": 9.0}


def vanish(mid, traded):
    clock = dp.WallClock()
    rows = {"ask": [[200.0, 50.0], [400.0, 1.0]], "bid": []}
    clock.update("k", [ASK], 1000.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [ASK], 1090.0, 10.0, mid=150.0, rows=rows)
    clock.update("k", [], 1091.0, 10.0, mid=mid, rows={"ask": [[400.0, 1.0]], "bid": []}, traded=lambda lo, hi, since: traded)
    return clock.gone("k")


def test_with_trades_eaten_needs_real_volume():
    eaten = vanish(205.0, 30.0)
    assert eaten[0]["kind"] == "eaten" and eaten[0]["proof"] and eaten[0]["traded"] == 30.0
    # the price reached the wall but almost nothing traded: pulled, the spoofing case of the reel
    assert vanish(205.0, 2.0)[0]["kind"] == "pulled"
    assert vanish(100.0, 0.0)[0]["kind"] == "vanished"


def test_cache_uses_the_stream_book_and_tracks_walls_every_second():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    asks = [(str(90010 + 10 * k), "50" if k == 3 else "1") for k in range(200)]
    bids = [(str(89990 - 10 * k), "1") for k in range(200)]
    st.feed(ev(101, 101))
    st.on_snapshot(snap(bids, asks, last=100))
    calls = []
    cache = dp.DepthCache(fetch=lambda *a: calls.append(a) or {"bids": [], "asks": []})
    cache.stream = st
    out = cache.get("BTCUSDT", "spot", "1m")
    assert out.get("live") and not calls and any(w["side"] == "ask" for w in out["important"])
    for _ in range(70):  # the wall stands a minute, charts closed
        clock.t += 1
        st.feed(ev(st.sync.last_u + 1, st.sync.last_u + 1))
        ds.tick(st, cache)
    st.feed({"e": "aggTrade", "s": "BTCUSDT", "p": "90040", "q": "1"})
    clock.t += 1
    st.feed(ev(st.sync.last_u + 1, st.sync.last_u + 1, asks=[("90040", "0")]))  # pulled, 1 of 50 traded
    ds.tick(st, cache)
    out = cache.get("BTCUSDT", "spot", "1m")
    assert [(g["kind"], g["proof"]) for g in out["gone"]] == [("pulled", True)]


def test_stream_stays_off_without_the_switch(monkeypatch):
    monkeypatch.delenv("TIM_DEPTH_STREAM", raising=False)
    monkeypatch.setattr(ds, "STREAM", None)
    assert ds.start(dp.DepthCache(fetch=lambda *a: {})) is None
