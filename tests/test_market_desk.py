"""Market read /desk (Uzi 16.12.2026): auction, flow, price and the IF-THEN reading from one chart model."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timezone

from src.dashboard import market_desk, public_auth, public_en
from src.dashboard.public_en import desk_page
from tests.test_public_dashboard import _get, _login, server  # noqa: F401

DAY = 86400
T0 = 1_797_000_000 - 1_797_000_000 % DAY
NOW = datetime.fromtimestamp(T0 + 6 * DAY + 15 * 3600, timezone.utc)


def _profile(day: int, poc: float, half: float = 400, running: bool = False) -> dict:
    rows = [{"price": poc + d, "volume": 100.0 - abs(d) / 20} for d in range(-1200, 1201, 100)]
    return {"label": f"{day + 1:02d}.12.", "start": T0 + day * DAY, "end": T0 + (day + 1) * DAY, "running": running,
            "complete": not running, "step": 100.0, "delta": -50.0, "poc": poc, "val": poc - half, "vah": poc + half, "rows": rows}


def _model(pocs: list[float], wave: float = 0.02, drift: float = -0.0006) -> dict:
    """Hourly candles: a slow drift with 2 % waves (swings), one profile per day, rising open interest."""
    candles, price = [], 50_000.0
    for i in range(6 * 24 + 15):
        price *= 1 + drift + (wave / 6 if (i // 6) % 2 == 0 else -wave / 6)
        candles.append({"time": T0 + i * 3600, "open": price, "high": price * 1.002, "low": price * 0.998, "close": price, "closed": True})
    profiles = [_profile(i, p) for i, p in enumerate(pocs)] + [_profile(len(pocs), pocs[-1] - 900, running=True)]
    return {"symbol": "BTCUSDT", "last": candles[-1]["close"], "candles": candles, "volume_profile": profiles,
            "oi": {"points": [[c["time"], 100_000 + i * 50] for i, c in enumerate(candles)], "stale": False},
            "cvd": {"perp": [[c["time"], -i * 10.0] for i, c in enumerate(candles)], "spot": [[c["time"], -i * 2.0] for i, c in enumerate(candles)]},
            "funding": {"points": [[T0 + i * 28800, 0.005, 0.005] for i in range(20)], "current_8h": 0.005},
            "liquidations": {"items": []}, "drawings": [{"group": "naked", "name": "nPOC 02.12.", "price": 47_000.0}],
            "tpo": [{"label": "06.12.", "running": True, "poc": 45_000, "vah": 45_400, "val": 44_600, "high": 46_000, "low": 44_000,
                     "rows": [{"price": 44_000, "count": 3}, {"price": 46_000, "count": 1}]}]}


def test_value_moving_lower_gives_a_short_with_the_trend_first():
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    assert desk["status"] == "OK"
    assert desk["auction"]["state"] == "migrating" and desk["auction"]["migration"]["direction"] == "down"
    assert desk["price_read"]["structure"] == "down"
    sides = [(p["kind"], p["side"]) for p in desk["plans"]]
    assert sides[0] == ("with_trend", "short") and ("against_trend", "long") in sides  # never two longs in a downtrend
    tpo = desk["auction"]["tpo"][0]
    assert tpo["poor_low"] and not tpo["poor_high"]
    assert desk["auction"]["naked"][0]["price"] == 47_000.0 and desk["group_mood"] == "down"
    en, de = market_desk.reading(desk, "en"), market_desk.reading(desk, "de")
    assert "Value moving lower" in en["auction"] and "WITH THE TREND" in en["plans"][0]["text"]
    assert "Wert wandert tiefer" in de["auction"] and "MIT DEM TREND" in de["plans"][0]["text"]
    assert "open interest" in en["flow"] or en["flow"].startswith("No move")


def test_overlapping_days_are_read_as_one_range_traded_at_its_edges():
    desk = market_desk.build(_model([45_000, 45_100, 44_950, 45_050, 45_000, 45_020], wave=0.02, drift=0.0), None, None, None, now=NOW)
    a = desk["auction"]
    assert a["state"] == "balance" and a["range"]["days"] >= 3
    assert {p["kind"] for p in desk["plans"]} == {"fail_down", "fail_up"}
    assert any(day["in_range"] for day in a["days"])
    assert "ONE range" in market_desk.reading(desk, "en")["auction"]


def test_flow_counts_only_the_candles_of_the_move():
    """A CVD point holds its own candle's flow: the candle before and the candle after the move stay out."""
    closes = [100.0, 100.0, 96.0, 92.0, 92.2]
    candles = [{"time": T0 + i * 3600, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c} for i, c in enumerate(closes)]
    flow = [0.0, 5.0, -30.0, -40.0, 500.0]  # per candle; big buying only after the low
    cvd = [[c["time"], 1000.0 + sum(flow[:i + 1])] for i, c in enumerate(candles)]
    candles[1]["high"] = 100.5
    read = market_desk._flow(candles, {"cvd": {"perp": cvd}, "oi": {}})
    assert (read["t0"], read["t1"]) == (T0 + 3600, T0 + 4 * 3600)
    assert read["cvd_btc"] == 5.0 - 30.0 - 40.0 and read["absorbed"] is None
    for hole in (0, 2, 3):  # start, middle or end missing: no sum instead of an old value
        assert market_desk._flow(candles, {"cvd": {"perp": cvd[:hole] + cvd[hole + 1:]}, "oi": {}})["cvd_btc"] is None


def test_empty_model_gives_an_empty_read_and_a_waiting_page():
    assert market_desk.build({"candles": []}, now=NOW)["status"] == "EMPTY"
    open_only = _model([50_000, 49_000, 48_000])
    for candle in open_only["candles"]:
        candle["closed"] = False
    assert market_desk.build(open_only, now=NOW)["status"] == "EMPTY"
    bare = _model([50_000, 49_000, 48_000, 47_000])
    bare.pop("oi"), bare.pop("cvd"), bare.pop("funding")
    desk = market_desk.build(bare, now=NOW)
    assert desk["status"] == "OK" and "<p class='dk-none'>–</p>" in desk_page(desk, "en")
    assert "being computed" in desk_page(None, "en") and "Die Rechnung läuft noch" in desk_page({"status": "EMPTY"}, "de")


def test_page_has_reading_chart_and_three_columns_and_no_script_in_the_numbers():
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    html = desk_page(desk, "en")
    for word in ("1 Auction", "2 Price", "3 Flow", "If-then 1", "data-layout='tim:desk'", "Value per day", "TPO per day",
                 "Last big move measured", "Open interest, 3 days", "Nearest marks above and below the price", "Paper map, not a signal"):
        assert word in html, word
    assert html.count("<script") == 2  # only the chart library and the chart app
    assert "data-space='desk2'" in html and "data-lines='[{&quot;price&quot;" in html and "class='dk-key'" in html


def test_lower_part_has_three_topics_with_the_tables_folded_and_says_nothing_twice():
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    for lang, folded in (("en", "All numbers"), ("de", "Alle Zahlen")):
        html, topics = desk_page(desk, lang), public_en.desk_topics(desk, lang)
        assert topics in html and topics.count("<article class='dk-topic") == topics.count(folded) == 3
        for text in (market_desk.reading(desk, lang)[key] for key in ("auction", "price", "flow")):
            assert html.count(f"<p>{public_en._safe(text)}</p>") == 1
        shown = re.sub(r"<details.*?</details>", "", topics, flags=re.S)
        assert "TPO" not in shown and "OTE" not in re.sub(r"<table class='dk-table dk-marks'>.*?</table>", "", shown, flags=re.S)
    assert "▼ down" in public_en.desk_topics(desk, "en")


def test_the_price_topic_explains_a_break_that_overrules_the_old_pattern():
    desk = _broken_up(3, 1.0)
    assert desk["price_read"]["break"]["state"] in ("holding", "confirmed")
    for lang in ("en", "de"):
        price = public_en.desk_topics(desk, lang).split("<article class='dk-topic")[2]
        assert market_desk.break_text(desk, lang) in price.split("<div class='dk-box'>")[0]


def test_nearest_marks_stand_in_order_around_the_price():
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, None, now=NOW)
    table = public_en.desk_marks(desk, "en", lambda _, english: english)
    prices = [float(x.replace(",", "")) for x in re.findall(r"</td><td class='dk-num'>([\d,]+)</td>", table)]
    assert prices == sorted(prices, reverse=True) and 3 <= len(prices) <= 9 and "Price now" in table


def test_the_read_stands_under_the_chart_for_members_only(server):  # noqa: F811
    public, base = server
    public.desk_stop.set()
    public.desk_thread.join(timeout=30)
    public.desk = None
    assert "it appears here in a minute" in public.desk_html()
    public.desk = {"status": "OK"}  # broken: the box stays, so the page text goes on refreshing
    assert "id='tc-desk' data-fresh" in public.desk_html()
    assert "id='tc-text-age'" in public_en.chart_page("BTCUSDT", "1h", "", public.desk_html())
    public.desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, None, now=NOW)
    status, headers, body = _get(base + "/chart")
    assert status == 200 and body.index("id='tc-live-chart'") < body.index("id='tc-desk' data-fresh") and "1 Auction" in body
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in headers["Content-Security-Policy"]
    assert "tc-desk" not in public.render_page("/chart", {}, member=False)
    assert "tc-desk" in public.render_page("/chart", {}, member=True)


def test_desk_needs_login_members_see_it_and_csp_fits(server, tmp_path):  # noqa: F811
    public, base = server
    public.desk_stop.set()
    public.desk_thread.join(timeout=30)  # the background read of the test data must not overwrite this one
    public.desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, None, now=NOW)
    assert _get(base + "/desk", headers={"Authorization": ""})[0] == 401
    status, headers, body = _get(base + "/desk?lang=de")
    assert status == 200 and "Markt-Read BTC" in body and "MIT DEM TREND" in body
    assert "Markt-Read (1h, BTC): Wenn-Dann-Marke aus den Karten oben" in body
    assert "Markt-Read (1h, BTC): Ziel Short / Ziel Long" in body
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in headers["Content-Security-Policy"]
    assert public_auth.may_open("member", "/desk") and "/desk" in public_auth.PROTECTED
    member = {**_login(public_auth.add_member("gast2"), user="gast2"), "Cookie": public_auth.make_device_cookie("Max")[0]}
    assert _get(base + "/desk", headers=member)[0] == 200
    assert "href='/desk'" in _get(base + "/chart")[2]


def test_chart_lines_name_every_level_and_merge_close_ones() -> None:
    """Uzi 16.12.2026 17:32: every line on the /desk chart says what it is; close levels share one line."""
    desk = {"status": "OK", "price": 44000.0,
            "plans": [{"side": "short", "kind": "with_trend", "level": 44431.0, "target": 43229.4},
                      {"side": "long", "kind": "against_trend", "level": 44431.0, "target": 45300.0}],
            "auction": {"range": None, "yesterday": {"poc": 45300.0, "val": 44600.0, "vah": 45900.0}},
            "positioning": {"gamma": {"levels": [{"key": "put_wall", "price": 40000.0}, {"key": "call_wall", "price": 60000.0}]},
                            "liq": [{"label": "x", "price": 48975.0}]}}
    lines = market_desk.chart_lines(desk, "de")
    titles = {line["title"] for line in lines}
    assert "Markt-Read (1h, BTC): Ziel Long (ungetestet) · POC gestern" in titles
    assert "Markt-Read (1h, BTC): Wenn-Dann-Marke (ungetestet)" in titles
    assert "POC gestern" not in titles  # only the merged directional line carries the prefix
    english = {line["title"] for line in market_desk.chart_lines(desk)}
    assert "Market read (1h, BTC): Target long (untested) · POC yesterday" in english
    assert "POC yesterday" not in english
    assert sum(line["price"] == 44431.0 for line in lines) == 1
    assert not any(line["price"] == 60000.0 for line in lines)  # far away: only in the columns
    assert market_desk.chart_lines({"status": "EMPTY"}) == []


def test_verdict_names_lean_trade_status_and_next_zone() -> None:
    """Uzi 16.12.2026 17:41: "TIM ist so gestimmt, das ist der Trade. Fertig. Nächste Zone, wie sieht's aktuell aus?"."""
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    v = market_desk.verdict(desk)
    assert v["lean"] == "short" and v["trade"]["side"] == "short" and v["status"] in ("wait", "at_level", "target_done")
    assert v["above"] is None or v["above"]["price"] > desk["price"]
    html = desk_page(desk, "de")
    assert "TIM jetzt: SHORT-Neigung" in html and "Der Trade" in html and "Ungültig bei" in html
    assert market_desk.verdict({"status": "EMPTY"}) is None


def test_verdict_stays_as_in_7e047b21_and_only_line_titles_get_the_prefix() -> None:
    short = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    long = market_desk.build(_model([45_000, 46_000, 47_000, 48_000, 49_000, 50_000], drift=0.0006), "UP", None, "up", now=NOW)
    neutral = market_desk.build(_model([45_000] * 6, wave=0.0, drift=0.0), None, None, None, now=NOW)
    at_level = {**short, "price": 46673.27540908112}
    cases = [
        (short,
         ("short", "strong", {"structure": -1, "value": -1, "flow": -1, "usd": 0}, {"side": "short", "kind": "with_trend",
          "level": 46673.27540908112, "target": 45400.59447345636}, "wait", 1.7608965854554157),
         (46050.0, "#7db4ff", False, False, 2), (45731.8, "#56c8f5", False, False, 1),
         ("High-volume node (HVN)", "Previous day low (PDL)"), ("Volumen-Hoch (HVN)", "Vortag-Tief (PDL)")),
        (long,
         ("long", "strong", {"structure": 1, "value": 1, "flow": 1, "usd": 0}, {"side": "long", "kind": "with_trend",
          "level": 54747.25889394139, "target": 55876.82760269359}, "wait", -1.368436273645605),
         (55876.8, "#26a69a", True, False, 1), (55479.8, "#56c8f5", False, False, 1),
         ("Market read (1h, BTC): Target long (untested)", "Previous day high (PDH)"),
         ("Markt-Read (1h, BTC): Ziel Long (ungetestet)", "Vortag-Hoch (PDH)")),
        (neutral,
         ("neutral", "none", {"structure": 0, "value": 0, "flow": 0, "usd": 0}, {"side": "short", "kind": "fail_up",
          "level": 45800.0, "target": 45000.0}, "wait", -8.4),
         (50100.0, "#3ddc97", False, False, 1), (49900.0, "#ff6b6b", False, False, 1),
         ("Monday high · Weekend high · Previous day high (PDH)", "Monday low · Weekend low · Previous day low (PDL)"),
         ("Montag-Hoch · Wochenende oben · Vortag-Hoch (PDH)", "Montag-Tief · Wochenende unten · Vortag-Tief (PDL)")),
        (at_level,
         ("short", "strong", {"structure": -1, "value": -1, "flow": -1, "usd": 0}, {"side": "short", "kind": "with_trend",
          "level": 46673.27540908112, "target": 45400.59447345636}, "at_level", 0.0),
         (46673.3, "#e8ecf3", False, False, 2), (46400.9, "#ffb86b", False, True, 1),
         ("Market read (1h, BTC): If-then level (untested)", "Market read (1h, BTC): OTE Short 0.786"),
         ("Markt-Read (1h, BTC): Wenn-Dann-Marke (ungetestet)", "Markt-Read (1h, BTC): OTE Short 0.786")),
    ]
    for desk, expected, above, below, en_titles, de_titles in cases:
        for lang, titles in (("en", en_titles), ("de", de_titles)):
            v = market_desk.verdict(desk, lang)
            assert (v["lean"], v["strength"], v["votes"], v["trade"], v["status"], v["distance_pct"]) == expected
            for side, old_line, title in (("above", above, titles[0]), ("below", below, titles[1])):
                line = v[side]
                assert (line["price"], line["color"], line["dashed"], line["dotted"], line["width"]) == old_line
                assert line["title"] == title


def test_crossing_a_named_line_is_found() -> None:
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    line = market_desk.chart_lines(desk)[0]
    hit = market_desk.crossed(line["price"] - 10, line["price"] + 10, desk)
    assert hit and hit["price"] == line["price"]
    assert market_desk.crossed(line["price"] + 5, line["price"] + 10, desk) is None
    assert market_desk.crossed(None, line["price"], desk) is None


def test_desk_loop_recomputes_at_once_when_a_line_is_crossed(monkeypatch) -> None:
    """Between two full reads only the price is looked at; a crossed line redoes the read and says why."""
    import threading
    import time

    from src.dashboard import public_server

    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    level = market_desk.chart_lines(desk)[0]["price"]
    prices = iter([level - 50] * 2 + [level + 50] * 100)
    built = []

    class Fake:
        desk = None
        desk_stop = threading.Event()

        def desk_price(self):
            return next(prices)

        def build_desk(self):
            built.append(time.time())
            return dict(desk)

    monkeypatch.setattr(public_server, "DESK_TICK", 0.01)
    fake = Fake()
    worker = threading.Thread(target=public_server.PublicDashboardServer.desk_loop, args=(fake,))
    worker.start()
    time.sleep(0.3)
    fake.desk_stop.set(); worker.join(timeout=5)
    assert len(built) == 2  # the first full read, then one at the crossing (the 5 minutes are not over)
    assert fake.desk["trigger"]["price"] == level


def test_week_imbalances_absorption_and_sessions() -> None:
    """Uzi 16.12.2026 20:55 "go alles": weekend as one range, Monday's marks, stacked imbalances, absorption, sessions."""
    from datetime import datetime as _dt, timezone as _tz

    now = _dt(2026, 12, 16, 20, 30, tzinfo=_tz.utc)  # Wednesday
    mon0 = _dt(2026, 12, 14, tzinfo=_tz.utc).timestamp()
    candles = []
    for h in range(-7 * 24, int((now.timestamp() - mon0) // 3600)):
        t = mon0 + h * 3600
        weekend = -48 <= h < 0
        base = 48_000 if h < 0 else 47_000 - 40 * h  # Monday on falls out of the weekend range
        candles.append({"time": t, "open": base + 50, "high": base + 200, "low": base - 200, "close": base,
                        "volume": 100 if weekend else 250, "closed": True})
    last = candles[-1]
    bars = [{"time": last["time"] - 3600, "delta": -30.0, "total": 400.0, "levels": [[last["low"] + 20 * i, 5, 5] for i in range(10)],
             "stacked": [[last["high"] + 300, last["high"] + 340, "bid"]]},
            {"time": candles[-3]["time"], "delta": 40.0, "total": 400.0, "levels": [[candles[-3]["low"], 100, 140]], "stacked": []}]
    candles[-3]["close"] = candles[-3]["open"] * 0.995  # aggressive buyers, price still fell: buying absorbed
    model = {"candles": candles, "footprint": {"step": 20.0, "bars": bars}}
    week = market_desk._week(candles, last["close"], now)
    assert week["weekend"]["volume_ratio"] == 0.4 and "broke_down" in week["events"] and week["where"] == "below"
    assert week["monday"]["high"] == 47_200 and "monday_low_broken" in week["events"]
    imb = market_desk._imbalances(model, candles, last["close"], now)
    assert imb and imb[0]["side"] == "sell" and imb[0]["high"] == last["high"] + 360
    absorbed = market_desk._absorptions(model, candles)
    assert absorbed and absorbed[-1]["kind"] == "buying"
    sessions = market_desk._sessions(model, now)
    assert sessions and sessions[-1]["name"] == "ny" and sessions[-1]["running"]
    text = market_desk.week_text({"week": week}, "de")
    assert "Wochenende" in text and "nach unten verlassen" in text and "Montag-Tief ist gebrochen" in text


def test_marks_previous_day_ema_month_open_and_ote() -> None:
    """Uzi 16.12.2026 21:22 "go pdh": PDH/PDL, EMA 200 (1h, 4h), monthly open and the OTE band of the last big leg."""
    from datetime import datetime as _dt, timezone as _tz

    now = _dt(2026, 12, 16, 20, 30, tzinfo=_tz.utc)
    m0 = _dt(2026, 12, 1, tzinfo=_tz.utc).timestamp()
    candles = [{"time": m0 - 40 * DAY + h * 3600, "open": 50_000.0, "high": 50_100.0, "low": 49_900.0, "close": 50_000.0, "closed": True}
               for h in range(int((now.timestamp() - (m0 - 40 * DAY)) // 3600))]
    first = next(c for c in candles if c["time"] == m0)
    first["open"] = 51_234.0
    for c in candles:
        if now.timestamp() - DAY - 20.5 * 3600 <= c["time"] < now.timestamp() - 20.5 * 3600:  # yesterday (UTC)
            c["high"], c["low"] = 52_000.0, 48_000.0
    marks = market_desk._marks(candles, [("L", 0, 40_000.0), ("H", 10, 44_000.0)], 43_000.0, now)
    assert marks["pdh"] == 52_000 and marks["pdl"] == 48_000 and marks["month_open"] == 51_234
    assert abs(marks["ema_1h"] - 50_000) < 1 and abs(marks["ema_4h"] - 50_000) < 1
    ote = marks["ote"]  # up leg 40k -> 44k: buy the pullback between 61.8 % and 78.6 %
    assert ote["side"] == "long" and round(ote["low"]) == 40_856 and round(ote["high"]) == 41_528 and ote["where"] == "above"
    # too few candles: no EMA, no month open; a short leg below 2.5 % gives no OTE
    few = market_desk._marks(candles[-50:], [("H", 0, 44_000.0), ("L", 5, 43_500.0)], 43_600.0, now)
    assert few["ema_1h"] is None and few["ema_4h"] is None and few["month_open"] is None and few["ote"] is None
    desk = {"status": "OK", "price": 43_000.0, "plans": [], "auction": {}, "marks": marks}
    titles = {x["title"] for x in market_desk.chart_lines(desk, "de")}
    assert {"Markt-Read (1h, BTC): OTE Long 0.618", "Markt-Read (1h, BTC): OTE Long 0.786"} <= titles
    near_pd = {x["title"] for x in market_desk.chart_lines(dict(desk, price=49_000.0), "de")}
    assert {"Vortag-Hoch (PDH)", "Vortag-Tief (PDL)", "Monatsanfang"} <= near_pd


def test_desk_now_file_for_the_bitunix_bot(tmp_path) -> None:
    """Uzi 17.12.2026 (TIM trades BTC on Bitunix): every good read lands atomically in one file with the verdict."""
    import json

    from src.dashboard import public_server

    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    target = tmp_path / "sub" / "desk_now.json"
    assert public_server.write_desk_now(desk, target)
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert doc["generated_at"] == desk["generated_at"] and doc["price"] == desk["price"]
    assert doc["verdict"]["trade"]["side"] == "short" and doc["verdict"]["status"] in ("wait", "at_level", "target_done")
    assert not (tmp_path / "sub" / "desk_now.json.tmp").exists()
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert public_server.write_desk_now(desk, blocker / "desk_now.json") is False  # an error never escapes
    assert public_server.desk_now_path().parent == tmp_path  # tests never touch the real home folder


def test_volume_nodes_find_thick_and_thin_spots_and_show_on_chart_and_page() -> None:
    step, price = 100.0, 47_000.0
    vol = {44_000.0 + i * step: 100.0 for i in range(60)}
    for i in range(60):                       # thick at 45,000, thin at 49,000, thick at 46,900
        p = 44_000.0 + i * step
        vol[p] = 400.0 if abs(p - 45_000) <= 200 else 400.0 if abs(p - 46_900) <= 200 else 10.0 if abs(p - 49_000) <= 200 else 100.0
    nodes = market_desk._nodes(step, vol, price)
    assert any(abs(z["mid"] - 45_050) < 300 for z in nodes["hvn"])
    assert any(abs(z["mid"] - 49_050) < 300 for z in nodes["lvn"])
    assert all(z["low"] < z["mid"] < z["high"] for z in nodes["hvn"] + nodes["lvn"])
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    desk["auction"]["nodes"] = {"days": 7, "hvn": [{"mid": desk["price"] * 0.99, "low": 1.0, "high": 2.0}], "lvn": []}
    assert any("HVN" in line["title"] for line in market_desk.chart_lines(desk))
    assert "HVN" in desk_page(desk, "en")


def test_equal_values_are_no_downtrend() -> None:
    day = {"poc": 100.0, "val": 99.0, "vah": 101.0}
    assert market_desk._migration([day, {"poc": 100.0, "val": 102.0, "vah": 103.0}]) == (0, 0)
    assert market_desk._migration([day, {"poc": 97.0, "val": 96.0, "vah": 98.0}]) == (1, -1)


def test_equal_highs_and_lows_have_no_structure(monkeypatch) -> None:
    pivots = [("H", 1, 46_000.0), ("L", 2, 45_000.0), ("H", 3, 46_000.0), ("L", 4, 45_000.0)]
    monkeypatch.setattr(market_desk, "_zigzag", lambda *_args: pivots)
    monkeypatch.setattr(market_desk, "_flow", lambda *_args: None)
    monkeypatch.setattr(market_desk, "_marks", lambda *_args: {})
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), None, None, None, now=NOW)
    assert desk["price_read"]["structure"] == "mixed"


def test_no_trade_is_named_against_the_lean() -> None:
    desk = market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, "down", now=NOW)
    desk["plans"] = [p for p in desk["plans"] if p["side"] == "long"]
    v = market_desk.verdict(desk)
    assert v["lean"] == "short" and v["trade"] is None and v["status"] is None
    assert desk_page(desk, "de").count("keine passende Marke in dieser Richtung") == 1
    assert "Kein Einstieg" not in desk_page(desk, "de")  # one explanation, not two


def test_a_range_target_is_never_the_entry_itself() -> None:
    model = _model([45_000] * 6, wave=0.02, drift=0.0)
    for day in model["volume_profile"][:-1]:  # the busiest row is also the lowest one of the value area
        day.update(val=45_000, vah=46_000, rows=[{**row, "volume": 150.0 if row["price"] == 45_000 else
                                                  100.0 if row["price"] > 45_000 else 0.01} for row in day["rows"]])
    desk = market_desk.build(model, None, None, None, now=NOW)
    assert desk["auction"]["state"] == "balance" and desk["auction"]["range"]["poc"] == desk["auction"]["range"]["val"]
    for plan in desk["plans"]:
        assert plan["target"] is None or abs(plan["target"] / plan["level"] - 1) > market_desk.MIN_TARGET


def test_an_older_day_is_not_called_yesterday() -> None:
    model = _model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000])
    assert market_desk.build(model, None, None, None, now=NOW)["auction"]["older_day"] is None
    model["volume_profile"][5]["complete"] = False
    desk = market_desk.build(model, None, None, None, now=NOW)
    assert desk["auction"]["older_day"] == "05.12."
    titles = " ".join(line["title"] for line in market_desk.chart_lines(desk, "de"))
    assert "05.12." in titles and "gestern" not in titles.replace("Hoch gestern", "").replace("Tief gestern", "")


def test_a_weekend_with_a_missing_hour_is_not_read() -> None:
    monday = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    first = datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp()
    candles = [{"time": first + i * 3600, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0} for i in range(60)]
    assert market_desk._week(candles, 100.0, monday) is not None
    assert market_desk._week(candles[:20] + candles[21:], 100.0, monday) is None


def _broken_up(closes: int, oi: float) -> dict:
    """A downtrend whose price jumps above the last lower high and closes there ``closes`` hours in a row."""
    model = _model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000])
    high = market_desk.build(model, "DOWN", None, None, now=NOW)["price_read"]["last_high"]
    for c in model["candles"][-closes:] if closes else []:
        c.update(open=high * 1.003, close=high * 1.004, low=high * 1.002, high=high * 1.005)
    model["last"] = high * 1.004
    model["candles"][30]["high"] = 55_000.0   # an old high nobody took since
    model["oi"]["points"] = [[t, 100_000.0] for t, _ in model["oi"]["points"][:-1]] + [[model["oi"]["points"][-1][0], 100_000.0 * (1 + oi / 100)]]
    return market_desk.build(model, "DOWN", None, None, now=NOW)


def test_a_break_counts_only_with_closes_and_new_positions() -> None:
    """22.12.2026: price ran 5 % above the last lower high and TIM still said "short, structure falling"."""
    for closes, oi, state, vote, first in ((0, 2, "open", -1, "trap"), (1, 2, "holding", 0, "trap"), (3, 0, "holding", 0, "trap"), (3, 2, "confirmed", 1, "broken")):
        desk = _broken_up(closes, oi)
        assert desk["price_read"]["structure"] == "down" and desk["price_read"]["break"]["state"] == state, (closes, oi)
        assert market_desk.verdict(desk)["votes"]["structure"] == vote and desk["plans"][0]["kind"] == first
        assert market_desk.break_text(desk, "de") in desk_page(desk, "de")


def test_old_highs_above_the_value_are_named_and_become_the_target() -> None:
    now = datetime(2026, 12, 22, 21, tzinfo=timezone.utc)
    end = int(now.timestamp())
    bars = [{"time": end - (400 - i) * 3600, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0} for i in range(400)]
    bars[100]["high"], bars[150]["high"], bars[200]["high"], bars[300]["high"], bars[395]["high"] = 130.0, 110.0, 120.0, 108.0, 104.0
    old = market_desk._old_extremes(bars, 103.0, now)
    assert old["open_highs"] == [108.0, 120.0]   # 110 was taken later by 120; 104 is too fresh; 130 is third
    assert old["pwh"] == 120.0 and old["pwl"] == 99.0  # bar 200 is Mon 14.12., inside last week
    desk = _broken_up(3, 2)
    broken = next(p for p in desk["plans"] if p["kind"] == "broken")
    assert broken["target"] == 55_000.0 and desk["marks"]["open_highs"][-1] == 55_000.0
