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
    assert stand["lead"] == {"tf": desk["price_read"]["tf"], "side": verdict["votes"]["structure"]}
    assert stand["context"] == {key: verdict["votes"][key] for key in ("value", "flow", "usd")}
    assert stand["idea"]["side"] == verdict["trade"]["side"] and stand["market"] == "BTC" and stand["old_since"] is None
    assert market_desk.verdict(desk) == verdict  # reading the stand changes nothing in the desk


def test_the_line_names_status_idea_lead_context_and_time_in_both_languages():
    stand = market_stand.build(_desk(), NOW.timestamp())
    en, de = market_stand.text(stand, "en"), market_stand.text(stand, "de")
    assert en.startswith("BTC · ") and "short lean" in en and f"leading: {stand['lead']['tf']} down" in en
    assert "context: fair price" in en and "order flow" in en and "dollar side" in en and "read of" in en and "Berlin" in en
    assert "idea: Short at" in en and "OLD" not in en
    assert "Short-Neigung" in de and "es führt:" in de and "Kontext: fairer Preis" in de and "Stand " in de


def test_an_old_read_says_so_in_the_line_and_no_read_gives_no_line():
    late = NOW.timestamp() + 3 * 3600
    stand = market_stand.build(_desk(), late)
    assert stand["old_since"] is not None and "OLD, data has stopped arriving" in market_stand.text(stand, "en")
    assert market_stand.line(None) == "" and market_stand.line({"status": "EMPTY"}) == ""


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
    words = market_stand.text(market_stand.build(server.desk), "en").split(" · read of")[0]
    assert words.replace("'", "&#x27;") in server.summary_html(member=True) or words in server.summary_html(member=True)
    assert "ms-line" not in server.summary_html(member=False)


def test_analysis_log_shows_the_stand_and_calls_its_entries_context():
    from src.dashboard.public_server import PublicDashboardServer
    from src.dashboard.state import DashboardState

    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.desk = _desk()
    words = market_stand.text(market_stand.build(server.desk), "de").split(" · Stand")[0]
    page = server.render_page("/analyses", {"lang": "de"}, member=True)
    assert words in page and "kein zweites Urteil" in page
    server.desk = None
    assert "ms-line" not in server.render_page("/analyses", {}, member=True).split("</style>")[-1]
