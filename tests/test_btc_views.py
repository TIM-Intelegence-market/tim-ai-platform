"""Bitcoin analysis /bitcoin (Uzi 22.12.2026): TIM's view and the outside view stay two separate views."""

from __future__ import annotations

import base64
import hashlib
import json
import re

from src.dashboard import btc_views, market_desk, public_auth
from tests.test_market_desk import NOW, _model
from tests.test_public_dashboard import _get, _login, server  # noqa: F401


def _desk() -> dict:
    return market_desk.build(_model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000]), "DOWN", None, None, now=NOW)


def _raw(price: float, **extra) -> dict:
    return {"name": "Autor A", "lean": "up", "text": {"en": "Holds <b>", "de": "Hält"}, "last": NOW.timestamp() - 600,
            "levels": [{"price": round(price * 0.98), "kind": "support", "note": {"en": "must hold"}}, {"price": "x"}, {"price": -1}, 7],
            "paths": [{"side": "up", "level": price * 1.01, "target": price * 1.04, "text": {"en": "If won back, higher."}},
                      {"side": "up", "level": price * 0.97, "target": price * 0.99, "text": {"en": "Old idea."}},
                      {"side": "sideways", "level": 1, "text": {"en": "no"}}], **extra}


def _write(path, raw) -> None:
    (path / btc_views.FILE_NAME).write_text(raw if isinstance(raw, str) else json.dumps(raw))


def test_load_keeps_good_entries_and_refuses_broken_files(tmp_path):
    assert btc_views.load(tmp_path) is None
    for bad in ("{nope", "[1]", " " * (btc_views.MAX_VIEW_BYTES + 1)):
        _write(tmp_path, bad)
        assert btc_views.load(tmp_path) is None
    _write(tmp_path, _raw(45_000.0))
    view = btc_views.load(tmp_path)
    assert len(view["levels"]) == 1 and len(view["paths"]) == 2 and view["paths"][0]["text"]["de"] == "If won back, higher."


def test_page_shows_two_cards_each_with_its_own_content(tmp_path):
    desk = _desk()
    _write(tmp_path, _raw(desk["price"]))
    html = btc_views.page(desk, btc_views.load(tmp_path), "en", now=NOW.timestamp())
    tim, other = html.split("bv-card--other'>", 1)
    assert html.count("<svg class='bv-pic'") == 2 and "<script" not in html
    assert "Own rules" in tim and "Autor A" not in tim.split("<body", 1)[1] and "must hold" in other and "WITH THE TREND" not in other
    assert "Holds &lt;b&gt;" in other and "Target already reached: Old idea." in other
    assert "The two views disagree right now." in html  # TIM short, the outside view up


def test_an_outdated_outside_view_is_marked(tmp_path):
    desk = _desk()
    _write(tmp_path, _raw(desk["price"], last=NOW.timestamp() - 30 * 3600))
    assert "more than a day old" in btc_views.page(desk, btc_views.load(tmp_path), "en", now=NOW.timestamp())
    then = NOW.timestamp() - 5 * 3600
    desk["candles"] = [[ts, o, h, low, close * (0.95 if ts <= then else 1)] for ts, o, h, low, close in desk["candles"]]
    _write(tmp_path, _raw(desk["price"], last=then))
    assert "since the last post" in btc_views.page(desk, btc_views.load(tmp_path), "en", now=NOW.timestamp())


def test_a_post_in_the_running_hour_and_a_crossed_level_are_marked(tmp_path):
    desk = _desk()
    price = desk["price"]
    ts, _o, h, _low, _c = desk["candles"][-1]
    desk["candles"][-1] = [ts, price * 0.96, h, price * 0.96, price]
    _write(tmp_path, _raw(price, last=ts + 60, paths=[{"side": "up", "level": price * 0.98, "text": {"en": "Break for higher."}},
                                                      {"side": "down", "level": price * 0.95, "text": {"en": "Break for lower."}}]))
    html = btc_views.page(desk, btc_views.load(tmp_path), "en", now=ts + 120)
    assert "Price has moved +4.2% since the last post" in html
    assert "Price is above this level now: Break for higher." in html and "<li class='bv-pd'>Break for lower." in html


def test_missing_views_never_break_the_page():
    assert "being computed" in btc_views.page(None, None, "en")
    html = btc_views.page(_desk(), None, "de", now=NOW.timestamp())
    assert "Die zweite Sicht ist gerade nicht verfügbar." in html and html.count("<svg class='bv-pic'") == 1


def test_price_above_the_last_lower_high_gives_a_trap_or_break_plan():
    """22.12.2026: TIM said "short" but offered a long far below whose target was long passed."""
    model = _model([50_000, 49_000, 48_000, 47_000, 46_000, 45_000])
    before = market_desk.build(model, "DOWN", None, None, now=NOW)
    high = before["price_read"]["last_high"]
    model["last"] = max(high, *before["auction"]["yesterday"].values()) * 1.02
    desk = market_desk.build(model, "DOWN", None, None, now=NOW)
    assert [(p["side"], p["kind"], p["level"]) for p in desk["plans"]] == [("short", "trap", high), ("long", "broken", high)]
    assert market_desk.verdict(desk)["trade"]["side"] == "short"
    assert len(market_desk.reading(desk, "de")["plans"]) == len(market_desk.reading(desk, "en")["plans"]) == 2
    assert "no hour has closed there yet" in btc_views.tim_view(desk, "en")["text"]


def test_labels_are_spread_and_stay_inside():
    ys = btc_views._spread([100, 101, 102, 489], 20, 0, 490)
    assert all(b - a >= 20 for a, b in zip(sorted(ys), sorted(ys)[1:])) and min(ys) >= 0 and max(ys) <= 490


def test_route_needs_login_and_csp_fits(server, tmp_path):  # noqa: F811
    public, base = server
    public.desk_stop.set()
    public.desk_thread.join(timeout=30)
    public.desk, public.group_view_dir = _desk(), tmp_path
    _write(tmp_path, _raw(public.desk["price"]))
    assert _get(base + "/bitcoin", headers={"Authorization": ""})[0] == 401
    status, headers, body = _get(base + "/bitcoin?lang=de")
    assert status == 200 and "Bitcoin-Analyse" in body and "Autor A" in body
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in headers["Content-Security-Policy"]
    member = {**_login(public_auth.add_member("gast3"), user="gast3"), "Cookie": public_auth.make_device_cookie("Max")[0]}
    status, _, body = _get(base + "/bitcoin", headers=member)
    assert status == 200 and "Second view" in body and not any(w in body for w in ("Autor A", "Holds", "must hold", "Old idea."))


def test_a_weak_lean_is_called_weak_and_a_crossed_level_needs_no_way_back():
    t = lambda d, e: e
    assert btc_views._lean_word("down", t, True) == "Slightly down (short), weak" and btc_views._lean_word("down", t) == "Leaning down (short)"
    candles = [[NOW.timestamp() - (10 - i) * 3600, 100, 101, 99, 100] for i in range(10)]
    draw = lambda level: btc_views.picture(candles, 100.0, {"levels": [], "paths": [{"side": "up", "level": level, "target": 103.0, "text": ""}]}, (95.0, 105.0), "x")
    assert "<circle" in draw(101.0) and "<circle" not in draw(98.0)


def test_tims_rules_are_marked_as_untested_on_card_market_read_and_chart_lines():
    from src.dashboard import market_desk as md

    t = lambda d, e: e
    view = {"name": "x", "lean": "up", "text": "", "paths": [], "levels": []}
    assert md.UNTESTED["en"] in btc_views._card("tim", view, "", "", "", 1.0, t)
    assert "Untested" not in btc_views._card("other", view, "", "", "", 1.0, t)
    for lang, word in (("en", "untested"), ("de", "ungetestet")):
        assert all(word in md.LINE_NAMES[lang][key] for key in ("trigger", "t_short", "t_long"))


def test_name_of_the_outside_view_is_for_the_owner_only(tmp_path):
    desk = _desk()
    _write(tmp_path, _raw(desk["price"]))
    html = btc_views.page(desk, btc_views.load(tmp_path), "en", now=NOW.timestamp(), named=False)
    assert "Autor A" not in html and "Second view" in html and "Only direction and levels" in html
    words = ("Holds", "must hold", "If won back, higher.", "Old idea.")
    assert not any(w in html for w in words)
    owner = btc_views.page(desk, btc_views.load(tmp_path), "en", now=NOW.timestamp())
    assert all(w in owner for w in words)


def test_an_old_read_says_so_on_both_pages():
    desk = _desk()
    made = NOW.timestamp()
    assert market_desk.stale_since({**desk, "candles": []}, made + 60) is None
    assert market_desk.stale_since(desk, made + 1300) == made
    fresh_calculation_old_candles = {**desk, "candles": [[made - 4 * 3600, 1, 1, 1, 1]]}
    assert market_desk.stale_since(fresh_calculation_old_candles, made) == made - 3 * 3600
    assert "Note: out of date, as of" in btc_views.page(desk, None, "en", now=made + 3600)
