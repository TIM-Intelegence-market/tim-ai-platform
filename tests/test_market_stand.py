"""One stand per market (package 2, Uzi 26.12.2026): the same line on every page, built from the unchanged market read."""
from src.dashboard import btc_views, market_desk, market_stand
from src.dashboard.public_en import desk_page
from tests.test_market_desk import NOW, _model

FALLING = [50_000, 49_000, 48_000, 47_000, 46_000, 45_000]


def _desk():
    return market_desk.build(_model(FALLING), "DOWN", None, "down", now=NOW)


def test_the_stand_repeats_the_market_read_and_adds_no_rule_of_its_own():
    desk = _desk()
    verdict, stand = market_desk.verdict(desk), market_stand.build(desk, NOW.timestamp())
    assert (stand["lean"], stand["strength"], stand["status"]) == (verdict["lean"], verdict["strength"], verdict["status"])
    assert stand["structure"] == {"tf": desk["price_read"]["tf"], "side": -1, "broke": False}
    assert {k: stand["votes"][k] for k in ("structure", "value", "flow")} == {k: verdict["votes"][k] for k in ("structure", "value", "flow")}
    assert stand["idea"] == verdict["trade"] and stand["market"] == "BTC" and stand["old_since"] is None
    assert market_desk.verdict(desk) == verdict  # reading the stand changes nothing in the desk


def test_the_line_names_lean_condition_status_voices_and_time_in_both_languages():
    desk = _desk()
    stand = market_stand.build(desk, NOW.timestamp())
    en, de = market_stand.text(stand, "en", desk), market_stand.text(stand, "de", desk)
    assert en.startswith("BTC · short lean") and "if-then: Short, if a bounce into" in en and "is rejected, target" in en
    assert "now: watching" in en and "the four voices behind it: structure 1h falling, fair price moving lower" in en
    assert "untested, not a signal" in en and "read of" in en and "Berlin" in en and "OLD" not in en
    assert "Short-Neigung" in de and "Wenn-Dann: Short, wenn ein Rücklauf an" in de and "ungetestet, kein Signal" in de
    assert "leading" not in en and "es führt" not in de  # the lean is a sum of four voices, no timeframe leads


def test_a_voice_without_data_says_so_and_a_helping_dollar_side_is_not_called_up():
    desk = _desk()
    assert desk["usd"] is None and "dollar side: no data" in market_stand.text(market_stand.build(desk), "en", desk)
    helped = dict(desk, usd={"status": "OK", "vote": 1})
    assert "dollar side helps" in market_stand.text(market_stand.build(helped), "en", helped)
    unclear = dict(desk, flow=dict(desk["flow"], kind="unclear"))
    assert "order flow: unclear or no data" in market_stand.text(market_stand.build(unclear), "en", unclear)
    assert market_desk.verdict(unclear)["votes"]["flow"] == 0  # the read itself still counts it as zero


def test_a_broken_level_is_told_beside_the_pattern_and_not_as_a_new_direction():
    desk = _desk()
    broke = {"level": 47_000.0, "side": "up", "closes": 1, "oi_pct": None, "state": "holding"}
    held = dict(desk, price_read=dict(desk["price_read"], **{"break": broke}))
    line = market_stand.text(market_stand.build(held), "en", held)
    assert market_desk.verdict(held)["votes"]["structure"] == 0
    assert "structure 1h falling (1 hourly close above 47,000: the break is not confirmed yet)" in line


def test_past_the_target_is_no_win_and_a_missing_idea_or_target_is_named():
    desk = _desk()
    idea = market_desk.verdict(desk)["trade"]
    ran = dict(desk, price=idea["target"] - 100)
    line = market_stand.text(market_stand.build(ran), "en", ran)
    assert market_desk.verdict(ran)["status"] == "target_done" and "price already past the target, do not chase" in line
    assert "reached" not in line and "done" not in line
    none = dict(desk, plans=[])
    assert "if-then: none" in market_stand.text(market_stand.build(none), "en", none)
    open_target = dict(desk, plans=[dict(p, target=None) for p in desk["plans"]])
    assert "target open" in market_stand.text(market_stand.build(open_target), "en", open_target)
    for kind in ("with_trend", "against_trend", "trap", "broken", "fail_up"):
        for side in ("short", "long"):
            assert "46,000" in market_stand.condition({"side": side, "kind": kind, "level": 46_000.0}, "de")


def test_an_old_read_says_since_when_and_no_read_gives_no_line():
    late = NOW.timestamp() + 3 * 3600
    desk = _desk()
    stand = market_stand.build(desk, late)
    assert stand["old_since"] is not None and "OLD, no data since " in market_stand.text(stand, "en", desk)
    assert market_stand.line(None) == "" and market_stand.line({"status": "EMPTY"}) == ""


def test_a_hole_in_the_candles_is_named_even_when_the_last_candle_is_fresh():
    desk = _desk()
    assert market_stand.missing_hours(desk) == 0 and "INCOMPLETE" not in market_stand.line(desk, "en", NOW.timestamp())
    holed = dict(desk, candles=[*desk["candles"][:-6], *desk["candles"][-4:]])
    assert market_stand.build(holed, NOW.timestamp())["old_since"] is None
    assert "INCOMPLETE, 2 hours are missing in the candles" in market_stand.line(holed, "en", NOW.timestamp())
    assert "UNVOLLSTÄNDIG, 2 Stunden fehlen" in market_stand.line(holed, "de", NOW.timestamp())


def test_only_a_really_empty_hour_counts_as_missing():
    hours = [NOW.timestamp() // 3600 * 3600 + i * 3600 for i in range(10)]
    assert market_stand.holes([]) == market_stand.holes(hours) == 0
    assert market_stand.holes([*hours, hours[4]]) == 0  # doubled
    for shift in (-1800, -600, -1, 1, 600, 1800):  # shifted either way, inside and at both ends
        for i in (0, 4, 9):
            assert market_stand.holes([*hours[:i], hours[i] + shift, *hours[i + 1:]]) == 0
    assert market_stand.holes([*hours[:4], hours[3], *hours[5:]]) == 1  # a double does not hide the empty hour
    assert market_stand.holes(reversed([*hours[:4], *hours[6:]])) == 2


def test_a_hole_older_than_the_kept_candles_is_named_too():
    model = _model(FALLING)
    assert market_stand.model_holes(model) == 0
    gone = dict(model, candles=[*model["candles"][:20], *model["candles"][23:]])
    desk = {**market_desk.build(gone, "DOWN", None, "down", now=NOW), "missing_hours": market_stand.model_holes(gone)}
    assert market_stand.holes(c[0] for c in desk["candles"]) == 0 and "INCOMPLETE, 3 hours" in market_stand.line(desk, "en", NOW.timestamp())
    before = dict(model, candles=[dict(model["candles"][0], time=model["candles"][0]["time"] - 200 * 3600), *[
        dict(model["candles"][0], time=model["candles"][0]["time"] - i * 3600) for i in range(60, 0, -1)], *model["candles"]])
    assert market_stand.model_holes(before) == 0  # outside the hours the read uses


def test_the_same_line_stands_on_market_read_and_bitcoin():
    desk = _desk()
    for lang in ("en", "de"):
        words = market_stand.line(desk, lang, NOW.timestamp()).split("</p>")[0].split(">")[-1]
        assert "BTC · " in words
        assert words in desk_page(desk, lang) and words in btc_views.page(desk, None, lang, now=NOW.timestamp())
    assert "<script" not in market_stand.line(desk, note="<script>x</script>")


def test_the_arrow_against_the_stated_lean_is_the_pale_one():
    desk = _desk()
    view = btc_views.tim_view(desk, "en")
    assert view["lean"] == "down" and {p["side"] for p in view["paths"]} == {"up", "down"}
    html = btc_views.page(desk, None, "en", now=NOW.timestamp())
    assert html.count("class='bv-against'") == 1  # the long path: still drawn, thin and pale
    neutral = dict(view, lean="mixed")
    candles = desk["candles"]
    span = btc_views.scale(candles, desk["price"], (neutral,))
    assert "bv-against" not in btc_views.picture(candles, desk["price"], neutral, span, "x")  # no lean, no pale arrow


def test_the_chart_text_starts_with_the_stand_for_members_only():
    from src.dashboard.public_server import PublicDashboardServer
    from src.dashboard.state import DashboardState

    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.desk = _desk()
    assert "BTC · short lean (clear) · if-then: Short, if" in server.summary_html(member=True)
    assert "ms-line" not in server.summary_html(member=False)
    server.desk = {"status": "OK"}  # a broken read: the stand fails, the chart text stays
    assert server.summary_html(member=True) and "ms-line" not in server.summary_html(member=True)


def test_analysis_log_shows_the_stand_and_calls_its_entries_context():
    from src.dashboard.public_server import PublicDashboardServer
    from src.dashboard.state import DashboardState

    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.desk = _desk()
    page = server.render_page("/analyses", {"lang": "de"}, member=True)
    assert "BTC · Short-Neigung (klar) · Wenn-Dann: Short, wenn" in page and "kein zweites Urteil" in page and "ungetestet, kein Signal" in page
    assert "ms-line" not in server.render_page("/analyses", {"lang": "de", "m": "ETH"}, member=True).split("</style>")[-1]
    server.desk = None
    assert "ms-line" not in server.render_page("/analyses", {}, member=True).split("</style>")[-1]


def test_the_server_hands_the_holes_of_the_full_model_to_the_stand(tmp_path):
    import threading
    from types import SimpleNamespace

    from src.dashboard.public_server import PublicDashboardServer

    model = _model(FALLING)
    gone = dict(model, candles=[*model["candles"][:20], *model["candles"][23:]])
    server = SimpleNamespace(english_model=lambda *a: gone, group_view_dir=tmp_path,
                             state=SimpleNamespace(lock=threading.Lock(), gamma={}, chart_series=dict))
    assert PublicDashboardServer.build_desk(server)["missing_hours"] == 3
