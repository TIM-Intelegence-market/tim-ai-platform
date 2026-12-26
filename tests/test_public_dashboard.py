"""Public read-only English view: allowlist, no writes, rate limit, English text, disclaimer."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src.dashboard import chart_live, public_auth
from src.dashboard.public_en import DISCLAIMER, english_chart_model, english_note, journal_page
from src.dashboard.public_server import PublicDashboardServer, RateLimiter, clean_query
from src.dashboard.state import DashboardState
from tests.test_chart_live import NOW, fake_fetch


@pytest.fixture
def server(tmp_path, monkeypatch):
    # A fresh cache: another test may have left the shared one in its pause after an exchange error.
    monkeypatch.setattr(chart_live, "CACHE", chart_live.KlineCache(fake_fetch()))
    state = DashboardState()
    state.plan_journal_path = tmp_path / "tim.json"
    state.plan_journal_struct_path = tmp_path / "struct.json"
    state.plan_journal_level_path = tmp_path / "level.json"
    monkeypatch.setenv(public_auth.AUTH_FILE_ENV, str(tmp_path / "auth.json"))
    PASSWORD[0] = public_auth.init_login(tmp_path / "auth.json")
    public = PublicDashboardServer(state, "127.0.0.1", 0)
    public.start()
    yield public, f"http://127.0.0.1:{public.httpd.server_address[1]}"
    public.stop()


PASSWORD = [""]


def _login(password: str | None = None, user: str = "uzi") -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password or PASSWORD[0]}".encode()).decode()}


def _get(url: str, method: str = "GET", headers: dict | None = None):
    # Every page needs the login since 16.12.2026; a test passes {"Authorization": ""} to go without.
    headers = {**_login(), **(headers or {})}
    try:
        with urlopen(Request(url, method=method, headers=headers or {}), timeout=10) as response:
            return response.status, dict(response.headers), response.read().decode()
    except HTTPError as error:
        return error.code, dict(error.headers), error.read().decode()


def test_binds_loopback_only():
    with pytest.raises(ValueError):
        PublicDashboardServer(DashboardState(), "0.0.0.0", 0)


def test_chart_page_is_english_with_disclaimer(server):
    _, base = server
    status, headers, body = _get(base + "/chart?symbol=ETHUSDT&tf=4h")
    assert status == 200
    assert "<html lang='en'>" in body and "Research, not financial advice. Observation and paper tracking only" in body and "research, not financial advice" in body
    assert "data-lang='en'" in body and "data-tf='4h'" in body and "data-symbol='ETHUSDT'" in body
    assert "data-action='none'>Untick all</button>" in body
    assert "id='tc-live-layouts'" in body and "<summary>Edit layout (single layers)</summary>" in body
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Robots-Tag"] == "noindex, nofollow"
    # No German UI words and no link into the internal Control Center.
    visible = re.sub(r"<style>.*?</style>", "", body, flags=re.S)
    for word in ("Zeitrahmen", "Kerzen", "Linien", "Freigabe", "/neu", "/api/state", "Mac", "Worker"):
        assert word not in visible


def test_internal_routes_are_not_served(server):
    _, base = server
    for path in ("/api/state", "/api/health", "/neu", "/neu/mac", "/neu/system", "/trader-journal", "/my-day", "/api/my-day", "/api/llm/explain",
                 "/api/rag", "/reports/x", "/setup-path", "/graphify", "/api/cockpit?area=mac", "/exports/analytics.json"):
        assert _get(base + path)[0] == 404, path


def test_writes_are_refused(server):
    _, base = server
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert _get(base + "/chart", method)[0] == 405


def test_root_redirects_to_chart_and_robots_disallow(server):
    _, base = server
    with urlopen(base + "/", timeout=10) as response:
        assert response.url.endswith("/chart")
    assert "Disallow: /" in _get(base + "/robots.txt")[2]


def test_chart_api_is_english(server):
    _, base = server
    status, _, body = _get(base + "/api/chart/live?symbol=BTCUSDT&tf=1h&evil=1")
    model = json.loads(body)
    assert status == 200 and model["symbol"] == "BTCUSDT" and model["candles"]
    assert model["groups"]["day"] == "Day (1D)" and model["groups"]["trend"] == "Trend lines"
    text = json.dumps([model["groups"], model["notes"], model.get("level_source"),
                       [(d["label"], d.get("note")) for d in model["drawings"]]], ensure_ascii=False)
    for word in ("lfd.", "Vortag", "Vorwoche", "Kerzen", "Tiefs", "Hochs", "läuft", "nicht", "gebrochen"):
        assert word not in text, word


def test_journal_page_english_and_empty_journals(server):
    _, base = server
    status, _, body = _get(base + "/journal?rule=level")  # retired rule (Uzi 30.10.2026): falls back to the start page
    assert status == 200 and "Paper journal" in body and "Level rule" not in body and "MID · 1h" in body and "Research, not financial advice. Observation and paper tracking only" in body
    assert "Strategies running now" in body and "<h2>Earlier strategies</h2>" in body  # Uzi 16.12.2026: active methods first
    status, _, body = _get(base + "/journal?rule=mid")  # an old rule journal, opened from the archive
    assert status == 200 and "No plans yet." in body and "<b>Archive.</b>" in body and "Strategies running now" not in body
    status, _, body = _get(base + "/api/plan-journal?rule=struct")
    assert status == 200 and "entries" in json.loads(body)


def test_rate_limit_per_client(server):
    public, base = server
    public.limiter = RateLimiter(per_minute=3)
    codes = [_get(base + "/robots.txt", headers={"CF-Connecting-IP": "203.0.113.9"})[0] for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert _get(base + "/robots.txt", headers={"CF-Connecting-IP": "203.0.113.10"})[0] == 200



def test_rate_limit_per_client_behind_ngrok(server):
    # ngrok appends the visitor address to X-Forwarded-For; a forged first entry does not help.
    public, base = server
    public.limiter = RateLimiter(per_minute=2)
    visitor = {"X-Forwarded-For": "198.51.100.1, 203.0.113.20"}
    codes = [_get(base + "/robots.txt", headers=visitor)[0] for _ in range(3)]
    assert codes == [200, 200, 429]
    assert _get(base + "/robots.txt", headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.21"})[0] == 200


def test_rate_limiter_window_resets():
    clock = [0.0]
    limiter = RateLimiter(per_minute=1, clock=lambda: clock[0])
    assert limiter.allow("a") and not limiter.allow("a")
    clock[0] = 61
    assert limiter.allow("a")


def test_clean_query_keeps_only_allowed_keys():
    assert clean_query("/chart", {"symbol": ["SOLUSDT"], "tf": ["1d"], "x": ["1"]}) == {"symbol": "SOLUSDT", "tf": "1d"}
    assert clean_query("/journal", {"rule": ["a" * 100]}) == {"rule": "a" * 16}


def test_english_model_translations():
    model = {"groups": {"running": "laufende POCs"}, "notes": ["Keine Kerzen für diese Auswahl.", "Irgendwas Neues und Unbekanntes"],
             "drawings": [{"name": "POC lfd.", "label": "1D POC lfd.", "note": "laufendes Tagesprofil"},
                          {"name": "Trend Tiefs ↗ gebrochen", "label": "4h Trend Tiefs ↗ gebrochen", "note": "durch die letzten zwei Swing-Tiefs (3 Kerzen je Seite)"}],
             "footprint": {"note": "Volume Profile und Footprint aus echten Trades gibt es nur für BTCUSDT: TIM sammelt nur dort Trades."},
             "level_source": "Binance-Klines (nur Anzeige)", "symbol": "SOLUSDT"}
    out = english_chart_model(model)
    assert out["groups"]["running"] == "running POCs"
    assert out["notes"] == ["No candles for this selection.", "Data note available in TIM's German view."]
    assert out["drawings"][0]["label"] == "1D POC (running)" and out["drawings"][0]["note"] == "running day profile"
    assert out["drawings"][1]["label"] == "4h Trend lows ↗ broken"
    assert out["drawings"][1]["note"] == "through the last two swing lows (3 candles per side)"
    assert out["footprint"]["note"].startswith("Volume profile and footprint from real trades exist only for BTCUSDT")
    assert out["level_source"] == "Binance klines (display only)" and out["name"] == "Solana"
    assert english_note("Level 1h: Börse nicht erreichbar (URLError).") == "Level 1h: Exchange not reachable, retrying shortly."


def test_journal_page_rows():
    entry = {"created_at": NOW.isoformat(), "direction": "LONG", "entry": 100000.0, "stop": 99000.0, "targets": [101500.0, None],
             "status": "CLOSED", "exit_reason": "STOP", "gross_r": -1.0, "net_r": -1.12, "excluded": {"reason": "Phantom"}}
    page = journal_page({"tim/1": {"entries": [entry]}}, "tim/1")
    assert "not counted (corrected) · closed (stop)" in page and "-1.12 R" in page and "TP1 101,500.00" in page


def _entry(minutes: int, status: str, net: float | None = None, excluded: bool = False, direction: str = "LONG") -> dict:
    from datetime import timedelta

    created = NOW + timedelta(minutes=minutes)
    entry = {"created_at": created.isoformat(), "direction": direction, "entry": 100000.0, "stop": 99000.0,
             "targets": [101500.0, 102000.0, 103000.0], "status": status}
    if status in ("FILLED", "CLOSED"):
        entry["filled_at"] = (created + timedelta(minutes=5)).isoformat()
    if status == "CLOSED":
        entry.update(closed_at=(created + timedelta(hours=1)).isoformat(), exit_reason="STOP" if net < 0 else "TP3",
                     gross_r=net + 0.2, net_r=net)
    if excluded:
        entry["excluded"] = {"reason": "Phantom"}
    return entry


def test_journal_page_puts_counted_trades_first_and_folds_the_rest():
    entries = ([_entry(i, "CLOSED", -1.36, excluded=True) for i in range(21)]
               + [_entry(100, "CLOSED", 1.21), _entry(200, "CLOSED", -2.06, direction="SHORT"),
                  _entry(300, "REPLACED"), _entry(400, "OPEN"), _entry(500, "FILLED", direction="SHORT")])
    page = journal_page({"tim/1": {"entries": entries}, "struct/1": {"entries": []}, "level/1": {"entries": []}}, "tim/1")
    main, corrected = page.split("Corrected entries, not counted", 1)
    # Headline: only the two counted trades, net −0.85 R, one win.
    assert "-0.85 R" in main and "-0.42 R" in main and "50 %" in main and "1 in trade · 1 waiting for entry" in main
    assert "not counted (corrected)" not in main  # corrected rows live only in the folded section
    assert corrected.count("not counted (corrected)") == 21 and "<small>(21)</small>" in page.split("Corrected entries")[1][:40]
    assert "Plans that never triggered" in main and "replaced" in main
    assert "<details class='pj-more'>" in page and "<polyline" in page  # folded sections and the result curve
    assert "class='pj-res pj-res--win'>Win<" in main and "class='pj-res pj-res--loss'>Loss<" in main
    assert "pj-tab pj-tab--active' href='/journal?rule=tim' aria-current='page'" in page and "/journal?rule=struct" in page
    assert " style=" not in page  # the CSP allows no inline style attributes


def test_journal_page_csp_matches_its_style(server):
    import base64
    import hashlib

    _, base = server
    status, headers, body = _get(base + "/journal")
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert status == 200 and f"style-src 'sha256-{digest}'" in headers["Content-Security-Policy"]
    assert "script-src 'none'" in headers["Content-Security-Policy"] and "<script" not in body


def test_journal_page_shows_the_three_timeframes_first():
    page = journal_page({"short": {"entries": []}, "mid": {"entries": [_entry(100, "CLOSED", 1.21)]}, "long": {"entries": []},
                         "tim": {"entries": [_entry(100, "CLOSED", -1.0)]}}, "")
    tabs = page.split("aria-label='Timeframe'>", 1)[1].split("</nav>", 1)[0]
    assert [n in tabs for n in ("SHORT · 15m", "MID · 1h", "LONG · 1D")] == [True, True, True]
    assert "pj-tab pj-tab--active' href='/journal?rule=mid' aria-current='page'><b>MID · 1h" in tabs  # MID is the default
    assert "TIM rule 30m" in page.split("Earlier test versions", 1)[1] and "no plan yet" in tabs
    assert "+1.21 R" in page and "/journal/trade?rule=mid&amp;id=" in page and "/chart?tf=1h" in page


@pytest.mark.parametrize("entry,text", [
    (_entry(1, "CLOSED", -1.2), "Price went against the plan and hit the stop."),
    ({**_entry(1, "CLOSED", 0.3), "exit_reason": "BREAK_EVEN_COSTS", "tp_hits": ["x"]}, "A third was taken at TP1 at 101,500.00; the rest closed at break-even + costs."),
    ({**_entry(1, "CLOSED", 2.1), "exit_reason": "TP3", "tp_hits": ["a", "b", "c"]}, "All three targets were reached."),
    (_entry(1, "OPEN"), "Waiting for price to reach the entry."),
    (_entry(1, "REPLACED"), "Never filled: TIM drew new levels in the same direction."),
])
def test_explain_says_what_happened_in_plain_words(entry, text):
    from src.dashboard.public_en import explain

    sentence = explain({**entry, "scenario_type": "LIQUIDITY_SWEEP_REVERSAL", "market_state": "BALANCE"})
    assert sentence.startswith("Long on a reversal after a liquidity sweep in a range: entry 100,000.00, stop 99,000.00 (1.00 % away).")
    assert sentence.endswith(text)


def test_trade_page_has_every_number_and_unknown_ids_are_404(server, tmp_path):
    public, base = server
    entry = {**_entry(100, "CLOSED", -1.18), "id": "abc123def456", "fee_r": 0.1, "slippage_r": 0.08, "exit_price": 99000.0,
             "max_favorable_r": 0.4, "max_adverse_r": -1.0, "timeframe": "1h"}
    public.state.plan_journal_mid_path = tmp_path / "mid.json"
    public.state.plan_journal_mid_path.write_text(json.dumps({"schema": "tim_plan_journal/2", "entries": [entry]}))
    status, headers, body = _get(base + "/journal/trade?rule=mid&id=abc123def456")
    assert status == 200 and "Long · MID · 1h · closed · -1.18 R" in body and "Price went against the plan and hit the stop." in body
    assert "-0.10 R" in body and "-0.08 R" in body and "Worst during trade" in body and "<ol class='pj-steps'>" in body
    assert "script-src 'none'" in headers["Content-Security-Policy"]
    assert _get(base + "/journal/trade?rule=mid&id=ffffffffffff")[0] == 404
    assert _get(base + "/journal/trade?rule=mid&id=<script>")[0] == 404
    status, _, body = _get(base + "/api/plan-journal?rule=mid")
    assert status == 200 and json.loads(body)["entries"][0]["id"] == "abc123def456"


def test_public_chart_carries_tims_plans(server, tmp_path):
    from datetime import timedelta

    public, base = server
    opened = NOW - timedelta(hours=6)
    entry = {**_entry(0, "CLOSED", -1.18), "id": "abc123def456", "created_at": opened.isoformat(), "filled_at": opened.isoformat(),
             "closed_at": (opened + timedelta(hours=2)).isoformat(), "entry": 113000.0, "stop": 112500.0}
    public.state.plan_journal_struct_path = tmp_path / "struct.json"
    public.state.plan_journal_struct_path.write_text(json.dumps({"schema": "tim_plan_journal/2", "entries": [entry, {**entry, "id": "x", "excluded": {"r": 1}}]}))
    status, headers, body = _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers={"Authorization": ""})
    assert status == 200 and json.loads(body)["plans"] == [] and "abc123def456" not in body  # the Mac itself: no plans
    outside = {"Authorization": "", "CF-Connecting-IP": "203.0.113.9"}
    assert _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=outside)[0] == 401  # tunnel: login first
    assert _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers={**_login("wrong"), "CF-Connecting-IP": "203.0.113.9"})[0] == 401
    status, headers, body = _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=_login())
    model = json.loads(body)
    assert headers["Cache-Control"] == "no-store"
    assert json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers={"Authorization": ""})[2])["plans"] == []
    assert [(p["id"], p["group"], p["label"]) for p in model["plans"]] == [("abc123def456", "plans_old", "Structure 30m")]
    plan = model["plans"][0]
    assert plan["fill_t"] <= plan["close_t"] and plan["net_r"] == -1.18 and plan["entry"] == 113000.0
    from src.dashboard.pages.chart import APP_VERSION
    assert model["app_version"] == APP_VERSION  # an open public tab reloads after an update
    assert model["groups"]["plans_mid"] == "Old rule plans 1h" and "plans_mid" not in model["default_groups"]  # Uzi 15.12.2026
    assert {"plans_lagebild", "plans_gehirn"} <= set(model["default_groups"]) and model["groups"]["plans_gehirn"] == "AI brain trades (paper)"
    assert "plans_old" in model["groups"] and "plans_old" not in model["default_groups"]  # test versions start hidden
    assert json.loads(_get(base + "/api/chart/live?symbol=ETHUSDT&tf=30m")[2])["plans"] == []


def test_public_chart_carries_options_gamma_in_english(server):
    from datetime import datetime, timezone
    from pathlib import Path

    from src.options_gamma import build_gamma_snapshot

    public, base = server
    data = json.loads((Path(__file__).parent / "fixtures" / "options_gamma" / "deribit_book_summary_sample.json").read_text())
    with public.state.lock:
        snapshot = build_gamma_snapshot(data["result"], data["index_price"], datetime.fromisoformat(data["as_of"]))
        public.state.gamma = {"BTCUSDT": {**snapshot, "as_of": datetime.now(timezone.utc).isoformat()}}  # fresh, not stale
    model = json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m")[2])
    gamma = [d for d in model["drawings"] if d["group"] == "gamma"]
    assert model["groups"]["gamma"] == "Options gamma (Deribit)" and "gamma" in model["default_groups"]
    assert {"Opt Gamma Flip", "Opt Call Gamma Wall", "Opt Put Gamma Wall"} <= {d["label"] for d in gamma}
    text = json.dumps([(d["label"], d["note"]) for d in gamma], ensure_ascii=False)
    for word in ("hoch", "tief", "Händler", "Verfall", "größtes"):
        assert word not in text, word


def test_level_rule_is_retired_from_journals_and_chart(tmp_path):
    """Uzi 30.10.2026: "level rule 30m rausnehmen", no new trades. Its file is kept, just no longer listed."""
    from types import SimpleNamespace

    from src.dashboard.public_en import JOURNAL_KEYS, journal_page
    from src.dashboard.state import plan_journal_paths

    state = SimpleNamespace(plan_journal_path=tmp_path / "t.json", plan_journal_struct_path=tmp_path / "s.json",
                            plan_journal_level_path=tmp_path / "l.json")
    assert "level" not in plan_journal_paths(state) and "level" not in JOURNAL_KEYS
    page = journal_page({"tim": {"entries": []}, "struct": {"entries": []}, "level/1": {"entries": []}}, "level")
    assert "Level rule" not in page
    main_source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "rule=RULE_LEVEL" not in main_source


def _live_status(**over):
    status = {"schema": "tim-live-status/1", "updated_at": "2026-11-02T09:00:00+00:00", "venue": "Kraken Futures",
              "symbol": "PF_XBTUSD", "equity_usd": 58.3, "start_equity_usd": 57.05, "start_at": "2026-11-01T15:09:45+00:00",
              "position": None, "open_orders": 0, "trades_today": 1, "stopped": False, "auto_active": True,
              "risk_per_trade_usd": 1.0}
    status.update(over)
    return status


def test_live_page_shows_account_and_is_linked(server, tmp_path):
    public, base = server
    public.live_status_file = tmp_path / "live_status.json"
    status, headers, body = _get(base + "/live")
    assert status == 200 and "No live data right now." in body
    public.cache.items.clear()
    public.live_status_file = tmp_path / "live_status2.json"
    public.live_status_file.write_text(json.dumps(_live_status(position={"side": "short", "size_btc": 0.0002, "entry": 77719.5})))
    status, headers, body = _get(base + "/live")
    assert status == 200
    assert "58.30 $" in body and "+1.25 $" in body and "SHORT" in body and "0.0002 BTC at 77,719.50" in body
    assert "real-money test account" in body and "running" in body
    assert "script-src 'none'" in headers["Content-Security-Policy"]
    _, _, chart = _get(base + "/chart")
    assert "href='/live'" in chart


def test_live_page_flags_stale_stop_and_broken_files(tmp_path):
    from datetime import datetime, timezone

    from src.dashboard.public_en import live_page

    later = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
    page = live_page(_live_status(stopped=True), now=later)
    assert "older than expected" in page and "stopped" in page and "emergency stop" in page
    fresh = live_page(_live_status(), now=datetime(2026, 11, 2, 9, 5, tzinfo=timezone.utc))
    assert "older than expected" not in fresh and "none" in fresh
    assert "No live data right now." in live_page({"schema": "other"})
    assert "<script" not in live_page(_live_status(symbol="<script>x</script>"))
    # Uzi 26.12.2026: money taken out. An emptied, stopped account is an ended test, not -100 % that waits for plans.
    ended = live_page(_live_status(stopped=True, equity_usd=0.0, auto_active=False), now=later)
    assert "Test ended" in ended and "the owner took the money out" in ended and "Until the test ended, TIM traded" in ended
    assert "-100.00 %" not in ended and "waiting for a fresh" not in ended and "-57.05" not in ended
    lost = live_page(_live_status(stopped=False, equity_usd=0.0), now=later)  # without the stop it stays a plain account view
    assert "Test ended" not in lost and "-100.00 %" in lost

    public = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    try:
        public.live_status_file = tmp_path / "broken.json"
        public.live_status_file.write_text("{not json")
        assert public.live_status() is None
        public.live_status_file.write_text("[1, 2]")
        assert public.live_status() is None
        public.live_status_file.write_text("x" * 20_000)
        assert public.live_status() is None
    finally:
        public.httpd.server_close()


def test_live_page_names_the_traded_timeframes():
    from datetime import datetime, timezone

    from src.dashboard.public_en import live_page

    now = datetime(2026, 11, 2, 9, 5, tzinfo=timezone.utc)
    page = live_page(_live_status(), now=now)
    assert "15m" not in page and "fresh 1h plan" in page and "trades new 1h plans" in page
    assert "href='/journal?rule=mid'>1h paper journal" in page
    both = live_page(_live_status(timeframes=["1h", "15m", "<x>"]), now=now)
    assert "15m and 1h paper plans" in both and "href='/journal?rule=short'>15m paper journal" in both
    assert "<x>" not in both
    assert "fresh 1h plan" in live_page(_live_status(timeframes="15m"), now=now)
    three = live_page(_live_status(entry_timeframes=["1d", "1h", "15m"]), now=now)
    assert "15m and 1h and 1d paper plans" in three and "href='/journal?rule=long'>1d paper journal" in three


def test_private_pages_need_login_and_chart_stays_open(server, tmp_path):
    public, base = server
    for path in ("/live", "/journal", "/journal?rule=mid", "/journal/trade?rule=mid&id=abc", "/api/plan-journal"):
        status, headers, body = _get(base + path, headers={"Authorization": ""})
        assert status == 401 and "WWW-Authenticate" in headers and "Basic" in headers["WWW-Authenticate"], path
        assert "No live data" not in body and "Paper" not in body
        assert headers["Cache-Control"] == "no-store"
    assert _get(base + "/chart")[0] == 200
    assert _get(base + "/api/chart/live?symbol=BTCUSDT&tf=1h")[0] == 200
    assert _get(base + "/robots.txt")[0] == 200
    assert _get(base + "/live", headers=_login())[0] == 200
    assert _get(base + "/journal", headers=_login())[0] == 200


def test_wrong_login_is_refused_and_guessing_is_paused(server):
    public, base = server
    for _ in range(5):
        assert _get(base + "/live", headers=_login("wrong"))[0] == 401
    assert _get(base + "/live", headers=_login("wrong"))[0] == 429
    assert _get(base + "/live", headers=_login())[0] == 429  # the pause holds even for the right password
    assert _get(base + "/chart")[0] == 200


def test_wrong_user_and_odd_headers_are_refused(server):
    public, base = server
    assert _get(base + "/live", headers=_login(user="admin"))[0] == 401
    assert _get(base + "/live", headers={"Authorization": "Bearer abc"})[0] == 401
    assert _get(base + "/live", headers={"Authorization": "Basic !!!notbase64"})[0] == 401


def test_without_login_file_private_pages_stay_shut(server, tmp_path, monkeypatch):
    public, base = server
    monkeypatch.setenv(public_auth.AUTH_FILE_ENV, str(tmp_path / "missing.json"))
    assert _get(base + "/live", headers=_login())[0] == 503
    (tmp_path / "broken.json").write_text("{nope")
    monkeypatch.setenv(public_auth.AUTH_FILE_ENV, str(tmp_path / "broken.json"))
    assert _get(base + "/journal", headers=_login())[0] == 503
    assert _get(base + "/chart")[0] == 200


def test_login_file_holds_no_plain_password(tmp_path):
    password = public_auth.init_login(tmp_path / "a.json")
    text = (tmp_path / "a.json").read_text()
    assert password not in text and oct((tmp_path / "a.json").stat().st_mode & 0o777) == "0o600"


def test_guessers_cannot_shut_the_owner_out(server):
    public, base = server
    codes = [_get(base + "/live", headers={**_login("wrong"), "CF-Connecting-IP": f"10.0.0.{i}"})[0] for i in range(25)]
    assert codes == [401] * 25
    assert _get(base + "/live", headers={**_login(), "CF-Connecting-IP": "10.9.9.9"})[0] == 200


def test_only_one_slow_check_runs_at_a_time(server, monkeypatch):
    public, base = server
    monkeypatch.setattr(public_auth, "CHECK_WAIT", 0.05)
    public.check_slot.acquire()
    try:
        assert _get(base + "/live", headers=_login("wrong"))[0] == 429
    finally:
        public.check_slot.release()
    assert public.login_failures.fails.get("127.0.0.1") == []  # a check that never ran is not counted
    assert _get(base + "/live", headers=_login())[0] == 200


def test_burst_cannot_pass_the_limit():
    from src.dashboard.public_auth import FailureLimiter

    limiter = FailureLimiter()
    assert [limiter.reserve("a") for _ in range(7)] == [True] * 5 + [False] * 2


def test_variants_of_the_private_paths_are_shut(server):
    public, base = server
    for path in ("/live/", "/live//", "/journal/", "/api/plan-journal/"):
        assert _get(base + path, headers={"Authorization": ""})[0] == 401, path
    assert _get(base + "/live", method="HEAD", headers={"Authorization": ""})[0] == 401


def test_chart_page_text_names_plans_only_after_login(server, monkeypatch):
    from src.dashboard import analysis_summary

    public, base = server
    # The summary needs runtime candles; here only the hand-over counts: journals reach it only for a member.
    monkeypatch.setattr(analysis_summary, "build_summary", lambda series, journals, trades=None: {"journals": journals})
    monkeypatch.setattr(analysis_summary, "render_en", lambda summary: "<p>Paper plans: 1 running.</p>" if summary["journals"]
                        else "<p>Value area today.</p><p>No open paper plans: TIM is waiting.</p>")
    # Only the Mac's own deploy check reaches the chart without a login (loopback, no tunnel header), without plans.
    status, headers, page = _get(base + "/chart", headers={"Authorization": ""})
    assert status == 200 and "Value area today." in page and "paper plans" not in page.lower()
    status, headers, member = _get(base + "/chart", headers=_login())
    assert status == 200 and "Paper plans: 1 running." in member and headers["Cache-Control"] == "no-store"
    assert "paper plans" not in _get(base + "/chart", headers={"Authorization": ""})[2].lower()  # not reused
    tunnel = {"Authorization": "", "CF-Connecting-IP": "203.0.113.9"}
    assert _get(base + "/chart", headers=tunnel)[0] == 401  # a visitor through the tunnel must log in
    assert _get(base + "/chart", headers={"Authorization": "", "X-Forwarded-For": "203.0.113.9"})[0] == 401
    assert _get(base + "/guide", headers=tunnel)[0] == 401
    assert _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=tunnel)[0] == 401


def test_plan_guessing_through_the_chart_is_paused_too(server):
    public, base = server
    for _ in range(5):
        assert json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=1h", headers=_login("wrong"))[2])["plans"] == []
    assert _get(base + "/live", headers=_login())[0] == 429


def test_known_login_is_bound_to_the_login_file(tmp_path):
    known = public_auth.KnownLogins()
    public_auth.init_login(tmp_path / "a.json")
    first = public_auth.load_credentials(tmp_path / "a.json")
    known.add("Basic abc", first)
    assert known.has("Basic abc", first) and not known.has("Basic abd", first)
    public_auth.init_login(tmp_path / "a.json")
    assert not known.has("Basic abc", public_auth.load_credentials(tmp_path / "a.json"))


def test_chart_reading_page_is_switched_off(server):
    """Uzi 07.12.2026 ("die seite rausnehmen"): /reading is gone from the site and its menu; the analysis log stays."""
    public, base = server
    for headers in ({"Authorization": ""}, _login()):
        assert _get(base + "/reading", headers=headers)[0] == 404
        assert _get(base + "/reading?lang=de", headers=headers)[0] == 404
    chart = _get(base + "/chart")[2]
    assert "href='/reading'" not in chart and "href='/analyses'" in chart
    assert _get(base + "/analyses", headers=_login())[0] == 200


def test_chart_reading_needs_login_and_comes_in_two_languages(server, monkeypatch):
    import base64
    import hashlib

    from src.dashboard import public_en

    monkeypatch.setattr(public_en, "READING_PAGE_ON", True)  # switched off since 07.12.2026, kept to switch back on
    public, base = server
    assert _get(base + "/reading", headers={"Authorization": ""})[0] == 401
    status, headers, body = _get(base + "/reading?tf=1h&lang=de", headers=_login())
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert "TIM Chart-Deutung" in body and "Keine Anlageberatung" in body and "<svg" not in body
    # Uzi 23.11.2026 ("wie ein Chart-Layout"): the live chart opened on the AI overlay layout, with its own browser memory.
    assert "data-layout='tim:ai'" in body and "data-space='reading'" in body and "data-lang='de'" in body
    assert "tim_chart.js" in body and "script-src 'self'" in headers["Content-Security-Policy"]
    assert "class='rd-list'" in body
    assert "aria-current='page'>Deutsch" in body and "data-tf='30m'" in body and "BTC 1h" not in body  # one chart, one reading
    assert "Das große Bild" in body
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in headers["Content-Security-Policy"]
    status, _, body = _get(base + "/reading?tf=evil&lang=xx", headers=_login())
    assert status == 200 and "TIM chart reading" in body and "The big picture" in body
    assert "href='/reading'" in _get(base + "/chart")[2]


def test_chart_overlay_is_sent_only_after_login(server):
    public, base = server
    anonymous = json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers={"Authorization": ""})[2])
    assert "reading" not in anonymous
    member = json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=_login())[2])
    assert member["reading"] and {"en", "de"} <= set(member["reading"])
    assert {"reading", "reading_de"} <= set(member["groups"]) and "reading" not in member["default_groups"]


def test_analysis_page_needs_login_and_shows_the_watch_board(server, tmp_path):
    public, base = server
    from tests.test_watch_board import write_board

    public.watch_board_dir = write_board(tmp_path)
    assert _get(base + "/analyses", headers={"Authorization": ""})[0] == 401
    assert _get(base + "/analyses/img/btc-2.png", headers={"Authorization": ""})[0] == 401
    status, headers, body = _get(base + "/analyses?lang=de")
    assert status == 200 and "TIM beobachtet gerade" in body and "Tiefere Analyse" in body and "Bitcoin" in body
    assert "script-src 'none'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    status, headers, picture = _get(base + "/analyses/img/btc-2.png")
    assert status == 200 and headers["Content-Type"] == "image/png" and headers["Cache-Control"] == "no-store"
    assert _get(base + "/analyses/img/..%2Fboard.json")[0] == 404
    assert "tiefere Analyse" in _get(base + "/analyses?m=BTC&lang=de")[2]
    assert "href='/analyses'" in _get(base + "/chart")[2]


def test_group_page_needs_login_and_shows_the_local_view(server, tmp_path):
    import base64
    import hashlib
    import re

    public, base = server
    from tests.test_group_view import write_view

    public.group_view_dir = write_view(tmp_path)
    assert _get(base + "/group", headers={"Authorization": ""})[0] == 401
    status, headers, body = _get(base + "/group?lang=de")
    assert status == 200 and "Stimmung der Gruppe" in body and "Aktuelle Coins" in body and "Autor A" in body
    assert "script-src 'none'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in headers["Content-Security-Policy"]
    assert "Group mood" in _get(base + "/group?lang=xx")[2]
    assert "href='/group'" in _get(base + "/chart")[2]


def test_member_login_opens_chart_analyses_journal_but_not_live_or_group(server, tmp_path):
    """Uzi 16.12.2026: members of the signal group get their own view-only login (chart, analyses, journal)."""
    public, base = server
    from tests.test_watch_board import write_board

    public.watch_board_dir = write_board(tmp_path)
    member = _login(public_auth.add_member("gast1"), user="gast1")
    assert (tmp_path / public_auth.MEMBERS_FILE_NAME).stat().st_mode & 0o777 == 0o600
    for path in ("/journal", "/journal/trade?rule=mid&id=abc", "/api/plan-journal", "/analyses", "/analyses/img/btc-2.png"):
        assert _get(base + path, headers=member)[0] in (200, 404), path  # 404 only for the unknown trade id
    assert _get(base + "/journal", headers=member)[0] == 200 and _get(base + "/analyses", headers=member)[0] == 200
    assert _get(base + "/analyses/img/btc-2.png", headers=member)[0] == 200
    from tests.test_group_view import write_view

    public.group_view_dir = write_view(tmp_path / "group")
    status, _, body = _get(base + "/group", headers={**member, "Cookie": public_auth.make_device_cookie("Max")[0]})
    assert status == 200 and "Group mood" in body and "Autor A" not in body  # Uzi 26.12.2026: no names for members
    assert "Autor A" in _get(base + "/group")[2]  # the owner's own cache entry keeps them
    again = _get(base + "/group", headers={**member, "Cookie": public_auth.make_device_cookie("Max")[0]})[2]
    assert "Autor A" not in again  # and the owner's fresh entry never reaches a member
    for path in ("/live", "/logins"):
        status, _, body = _get(base + path, headers=member)
        assert status == 401 and "No live data" not in body, path  # 401: the browser offers another login
    assert "plans" in _get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=member)[2]
    with_plans = json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=member)[2])["plans"]
    assert json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m")[2])["plans"] == []  # cache: anonymous gets none
    assert with_plans == json.loads(_get(base + "/api/chart/live?symbol=BTCUSDT&tf=30m", headers=_login())[2])["plans"]
    assert _get(base + "/live", headers=_login())[0] == 200  # the owner still opens everything
    assert _get(base + "/journal", headers=_login(PASSWORD[0], user="gast1"))[0] == 401  # owner password, member name


def test_removed_or_wrong_member_login_is_refused(server, tmp_path):
    _, base = server
    password = public_auth.add_member("gast2")
    assert _get(base + "/journal", headers=_login("wrong", user="gast2"))[0] == 401
    assert _get(base + "/journal", headers=_login(password, user="gast2"))[0] == 200  # now remembered as checked
    assert public_auth.remove_member("gast2") and not public_auth.remove_member("gast2")
    assert _get(base + "/journal", headers=_login(password, user="gast2"))[0] == 401


def test_member_file_rules(tmp_path, monkeypatch):
    monkeypatch.setenv(public_auth.AUTH_FILE_ENV, str(tmp_path / "auth.json"))
    public_auth.init_login(tmp_path / "auth.json")
    for bad in ("uzi", "Gast", "", "a b", "x" * 33, "../x"):
        with pytest.raises(ValueError):
            public_auth.add_member(bad)
    password = public_auth.add_member("gast3")
    text = (tmp_path / public_auth.MEMBERS_FILE_NAME).read_text()
    assert password not in text and "gast3" in text
    assert public_auth.add_member("gast3") != password and len(public_auth.load_members()) == 1  # renew, no double
    (tmp_path / public_auth.MEMBERS_FILE_NAME).write_text("{broken")
    assert public_auth.load_members() == []  # a broken file lets no member in
    assert public_auth.may_open("owner", "/live") and not public_auth.may_open("member", "/live")
    assert public_auth.may_open("member", "/group") and public_auth.may_open("member", "/journal")
    assert not public_auth.may_open("member", "/logins") and public_auth.may_open("member", "/chart")


def test_logins_are_recorded_with_device_and_shown_only_to_the_owner(server, tmp_path):
    """Uzi 16.12.2026: every user and device should identify itself; the owner sees who logged in."""
    public, base = server
    member = _login(public_auth.add_member("gast4"), user="gast4")
    phone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"
    assert _get(base + "/journal", headers={**member, "User-Agent": phone})[0] == 200
    assert _get(base + "/journal", headers={**member, "User-Agent": phone})[0] == 200  # remembered: no second line
    assert _get(base + "/logins", headers=member)[0] == 401
    status, headers, body = _get(base + "/logins")
    assert status == 200 and "gast4" in body and "iPhone · Safari" in body and "Mitglied" in body
    assert headers["Cache-Control"] == "no-store" and "script-src 'none'" in headers["Content-Security-Policy"]
    assert _get(base + "/logins", headers={"Authorization": ""})[0] == 401
    log = public_auth.read_login_log(tmp_path / public_auth.LOGIN_LOG_NAME)
    assert [e["user"] for e in log].count("gast4") == 1 and PASSWORD[0] not in (tmp_path / public_auth.LOGIN_LOG_NAME).read_text()
    assert (tmp_path / public_auth.LOGIN_LOG_NAME).stat().st_mode & 0o777 == 0o600


def test_login_log_names_devices_and_stays_small(tmp_path):
    assert public_auth.device_name("Mozilla/5.0 (Linux; Android 14) Chrome/120 Mobile Safari/537.36") == "Android · Chrome"
    assert public_auth.device_name("Mozilla/5.0 (Windows NT 10.0) Chrome/120 Safari/537.36 Edg/120") == "Windows · Edge"
    assert public_auth.device_name(None) == "unbekannt"
    clock = [0.0]
    log, path = public_auth.LoginLog(clock=lambda: clock[0]), tmp_path / "log.jsonl"
    log.record("a", "member", "iPhone Safari/1", "1.2.3.4", path)
    log.record("a", "member", "iPhone Safari/1", "1.2.3.4", path)
    clock[0] = public_auth.LOG_QUIET + 1
    log.record("a", "member", "iPhone Safari/1", "1.2.3.4", path)
    log.record("<b>x</b>", "member", "", "5.6.7.8", path)
    assert len(public_auth.read_login_log(path)) == 3
    path.write_text("broken\n" + path.read_text())
    assert len(public_auth.read_login_log(path)) == 3
    assert "&lt;b&gt;" in __import__("src.dashboard.public_en", fromlist=["x"]).logins_page(public_auth.read_login_log(path))


def test_shared_member_login_asks_each_device_for_a_name_once(server, tmp_path):
    """Uzi 16.12.2026: one shared login, each person types a name, the device is recognised, the owner sees who."""
    public, base = server
    member = _login(public_auth.add_member("gruppe"), user="gruppe")
    status, _, body = _get(base + "/journal", headers=member)
    assert status == 200 and "Wer bist du?" not in body  # the question is off for pages (Uzi 20.12.2026)
    assert "Wer bist du?" not in _get(base + "/chart", headers=member)[2]
    status, headers, body = _get(base + "/name", headers=member)
    assert status == 200 and "Wer bist du?" in body and "action='/name'" in body
    assert "form-action 'self'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    assert "Bitte nur Buchstaben" in _get(base + "/name?n=%3Cb%3E", headers=member)[2]
    status, headers, _ = _raw_name(base + "/name?n=Max%20M.", member)
    assert status == 302 and headers["Location"] == "/chart"
    cookie = headers["Set-Cookie"].split(";")[0]
    assert "HttpOnly" in headers["Set-Cookie"] and "Secure" in headers["Set-Cookie"] and "SameSite=Lax" in headers["Set-Cookie"]
    assert public_auth.read_device_cookie(cookie)["person"] == "Max M."
    assert "Paper" in _get(base + "/journal", headers={**member, "Cookie": cookie})[2]  # named device goes straight in
    forged = cookie[:-3] + ("AAA" if not cookie.endswith("AAA") else "BBB")
    assert "Wer bist du?" not in _get(base + "/journal", headers={**member, "Cookie": forged})[2]
    assert "Wer bist du?" not in _get(base + "/journal")[2]  # the owner is never asked
    page = _get(base + "/logins")[2]
    assert "Max M." in page and "#" + public_auth.read_device_cookie(cookie)["device"] in page
    again = _raw_name(base + "/name?n=Tom", {**member, "Cookie": cookie})[1]["Set-Cookie"].split(";")[0]
    assert public_auth.read_device_cookie(again)["device"] == public_auth.read_device_cookie(cookie)["device"]


def _raw_name(url: str, headers: dict):
    import http.client
    from urllib.parse import urlparse as _up

    part = _up(url)
    conn = http.client.HTTPConnection(part.hostname, part.port, timeout=10)
    conn.request("GET", part.path + "?" + part.query, headers=headers)
    response = conn.getresponse()
    result = response.status, dict(response.getheaders()), response.read().decode()
    conn.close()
    return result


def test_person_names_and_device_cookies(tmp_path, monkeypatch):
    monkeypatch.setenv(public_auth.AUTH_FILE_ENV, str(tmp_path / "auth.json"))
    for good in ("Max", "Jörg M.", "O'Neil", "a"):
        assert public_auth.clean_person(good) == good
    assert public_auth.clean_person("  Max   M  ") == "Max M"
    for bad in ("", " ", "<b>", "x" * 33, "-x", "a;b"):
        assert public_auth.clean_person(bad) is None
    value, device = public_auth.make_device_cookie("Max")
    assert public_auth.read_device_cookie(f"other=1; tim_device={value}") == {"device": device, "person": "Max"}
    assert (tmp_path / public_auth.DEVICE_SECRET_NAME).stat().st_mode & 0o777 == 0o600
    assert public_auth.read_device_cookie("tim_device=abc.def") is None and public_auth.read_device_cookie(None) is None
    assert public_auth.read_device_cookie(f"tim_device={value}", secret=b"x" * 32) is None


def test_login_log_cannot_be_flooded_by_one_visitor(tmp_path):
    log, path = public_auth.LoginLog(clock=lambda: 100.0), tmp_path / "log.jsonl"
    for i in range(100):
        log.record("gruppe", "member", "", "9.9.9.9", path, person=f"n{i}", device_id=f"d{i}")
    log.record("gruppe", "member", "", "8.8.8.8", path, person="other")
    entries = public_auth.read_login_log(path)
    assert len(entries) == public_auth.LoginLog.PER_CLIENT_HOUR + 1 and entries[0]["person"] == "other"
    path.write_bytes(path.read_bytes() + b"\xff\xfe broken\n")
    assert len(public_auth.read_login_log(path)) == public_auth.LoginLog.PER_CLIENT_HOUR + 1



def test_parallel_pictures_of_one_page_all_pass_the_login(server, monkeypatch, tmp_path):
    public, base = server
    from tests.test_watch_board import write_board

    public.watch_board_dir = write_board(tmp_path)
    monkeypatch.setattr(public_auth, "CHECK_WAIT", 0.05)
    slow = public_auth.check_login
    monkeypatch.setattr(public_auth, "check_login", lambda *a: (__import__("time").sleep(0.3), slow(*a))[1])
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(7) as pool:
        codes = list(pool.map(lambda _: _get(base + "/analyses/img/btc-2.png", headers=_login())[0], range(7)))
    assert codes == [200] * 7  # Uzi 24.12.2026: before, most of them got 429 and showed as broken pictures


def test_parallel_wrong_password_still_counts(server, tmp_path):
    public, base = server
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(7) as pool:
        codes = sorted(pool.map(lambda _: _get(base + "/analyses/img/btc-2.png", headers=_login("wrong"))[0], range(7)))
    assert codes == [401] * public_auth.FAIL_LIMIT + [429] * (7 - public_auth.FAIL_LIMIT)


def test_chart_text_carries_its_time_and_an_age_note():
    """Review 26.12.2026: an open tab showed an old text beside live prices. The text names day and time of its
    writing, and a note that appears by itself after 15 minutes (CSS only, the page allows no inline script)."""
    import re

    from src.dashboard import analysis_summary, public_en
    from src.dashboard.layout import EXTRA_CSS

    page = public_en.chart_page("BTCUSDT", "30m", "<section class='cc-section tc-summary'><p>LONG</p></section>"
                                "<section class='cc-section tc-moves'><p>moves</p></section>")
    note = re.search(r"<p class='pub-age sev sev--warn'>This text was written at \d\d \w{3} \d\d:\d\d \(Central European time\)", page)
    assert note and "reload the page before you rely on it" in page
    assert "<div class='pub-sum'><section class='cc-section tc-summary'><p>LONG</p></section></div>" in page
    assert page.index("pub-sum") < page.index("pub-moves")  # only the analysis text fades, not the folded move list
    assert "animation:pub-age 1s linear 900s forwards" in EXTRA_CSS and "@keyframes pub-sum{to{opacity:.5}}" in EXTRA_CSS
    assert "class='pub-age" not in public_en.chart_page("BTCUSDT", "30m", "")
    assert analysis_summary._local("2026-12-25T15:00:00+00:00") == "25.12. 16:00"  # the 30m close is named with its day
