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


# --- Kurs live (Uzi 10.12.2026 "kurs live"): letzte Kerze aus den Strom-Trades -------------------------------------
from datetime import datetime, timedelta, timezone  # noqa: E402

T0 = datetime(2026, 12, 10, 13, 42, tzinfo=timezone.utc)


def kline(opened, o, h, low, c, v, closed=True):
    return {"symbol": "BTCUSDT", "timeframe": "1m", "open_time": opened.isoformat(),
            "close_time": (opened + timedelta(minutes=1)).isoformat(), "open": o, "high": h, "low": low, "close": c,
            "volume": v, "provenance": "BINANCE_PUBLIC_KLINES_CHART_DISPLAY", "closed": closed}


def trade(st, at_s, price, qty, when):
    st.feed({"e": "aggTrade", "s": "BTCUSDT", "p": str(price), "q": str(qty), "T": int(when.timestamp() * 1000)})


def test_live_candle_moves_and_a_new_minute_appears_before_the_klines_have_it():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    # Strom läuft seit 13:41:30: die 13:42-Kerze ist voll abgedeckt, die Kline (10 s alt) kennt nur 13:42:00-13:42:40.
    trade(st, 0, 48390, 0.5, T0 - timedelta(seconds=30))
    trade(st, 0, 48400, 1.0, T0 + timedelta(seconds=5))
    trade(st, 0, 48420, 1.0, T0 + timedelta(seconds=40))
    trade(st, 0, 48396, 0.5, T0 + timedelta(seconds=55))
    trade(st, 0, 48373, 2.0, T0 + timedelta(seconds=62))  # schon die 13:43-Kerze
    rows = [kline(T0 - timedelta(minutes=1), 48380, 48395, 48370, 48390, 9.0),
            kline(T0, 48400, 48420, 48400, 48420, 2.0, closed=False)]
    out = ds.live_candles(rows, 60, stream=st, now=T0 + timedelta(seconds=63))
    assert out is not rows and rows[-1]["close"] == 48420  # Eingabe bleibt unverändert
    assert [r["open_time"] for r in out] == [r["open_time"] for r in rows] + [(T0 + timedelta(minutes=1)).isoformat()]
    full = out[1]
    assert (full["open"], full["high"], full["low"], full["close"], full["volume"], full["closed"]) == (48400, 48420, 48396, 48396, 2.5, True)
    new = out[2]
    assert (new["open"], new["close"], new["volume"], new["closed"]) == (48373, 48373, 2.0, False)
    assert new["provenance"] == ds.LIVE_PROVENANCE
    assert out[0]["volume"] == 9.0  # vor Strom-Beginn: Kline-Volumen bleibt, nur Hoch/Tief/Schluss bewegt
    assert out[0]["close"] == 48390


def test_live_candle_keeps_the_exchange_volume_when_trades_are_missing():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    trade(st, 0, 48400, 1.0, T0 + timedelta(seconds=5))
    st.lost()  # Verbindung weg: ab hier fehlen Trades
    trade(st, 0, 48450, 0.1, T0 + timedelta(seconds=50))
    rows = [kline(T0, 48400, 48420, 48390, 48410, 7.0, closed=False)]
    out = ds.live_candles(rows, 60, stream=st, now=T0 + timedelta(seconds=51))
    assert (out[0]["open"], out[0]["high"], out[0]["low"], out[0]["close"], out[0]["volume"]) == (48400, 48450, 48390, 48450, 7.0)


def test_live_candle_needs_a_fresh_stream():
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    rows = [kline(T0, 48400, 48420, 48390, 48410, 7.0, closed=False)]
    assert ds.live_candles(rows, 60, stream=st, now=T0) is rows  # noch kein Trade
    trade(st, 0, 48450, 0.1, T0 + timedelta(seconds=10))
    clock.t += ds.FRESH_S + 1
    assert ds.live_candles(rows, 60, stream=st, now=T0 + timedelta(seconds=15)) is rows  # Strom steht


def test_latest_candle_takes_btc_spot_from_the_stream(monkeypatch):
    from src.dashboard import chart_live

    clock = Clock()
    st = ds.DepthStream(clock=clock)

    class Cache:
        calls = 0

        def get(self, symbol, interval, limit):
            Cache.calls += 1
            return [kline(T0, 48400, 48437, 48400, 48437, 2.0, closed=False)], None

    monkeypatch.setattr(chart_live, "CACHE", Cache())
    monkeypatch.setattr(chart_live, "TICK_CACHE", Cache())
    monkeypatch.setattr(ds, "STREAM", None)
    got = chart_live.latest_candle("BTCUSDT", "1m", "spot")  # ohne Strom: Kline-Abfrage wie bisher
    assert got["close"] == 48437
    monkeypatch.setattr(ds, "STREAM", st)
    trade(st, 0, 48373, 2.0, datetime.now(timezone.utc))
    got = chart_live.latest_candle("BTCUSDT", "1m", "spot")
    assert got["close"] == 48373 and got["market"] == "spot"
    monkeypatch.setattr(chart_live, "TICK_PERP_CACHE", Cache())
    assert chart_live.latest_candle("BTCUSDT", "1m", "perp")["close"] == 48437  # Perp nie aus dem Spot-Strom


def test_week_and_month_candles_follow_the_exchange_calendar():
    """Weeks start on Monday and months on the 1st: the stream must not add a second candle in between."""
    clock = Clock()
    st = ds.DepthStream(clock=clock)
    trade(st, 0, 48400, 1.0, T0 + timedelta(seconds=5))  # Thursday, 10.12.
    for opened, step in ((datetime(2026, 12, 7, tzinfo=timezone.utc), 604800), (datetime(2026, 12, 1, tzinfo=timezone.utc), 2678400)):
        rows = [kline(opened, 48000, 48300, 47900, 48200, 9.0, closed=False)]
        out = ds.live_candles(rows, step, stream=st, now=T0 + timedelta(seconds=10))
        assert [r["open_time"] for r in out] == [opened.isoformat()]
        assert (out[0]["high"], out[0]["close"], out[0]["closed"]) == (48400, 48400, False)
    november = [kline(datetime(2026, 11, 1, tzinfo=timezone.utc), 48000, 48300, 47900, 48200, 9.0)]
    new = ds.live_candles(november, 2678400, stream=st, now=T0 + timedelta(seconds=10))[-1]
    assert (new["open_time"][:10], new["close_time"][:10]) == ("2026-12-01", "2027-01-01")
