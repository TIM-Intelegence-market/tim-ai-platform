"""TIM's check of its own pages (package 1, Uzi 26.12.2026): each finding of the reviews is one check."""
import json
import time
from datetime import datetime, timezone

from src.dashboard import journal_active, selftest
from src.dashboard.public_server import PublicDashboardServer
from src.dashboard.state import DashboardState

NOW = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc).timestamp()


def ctx(**change):
    pages = {(path, role): "<p>ok</p>" for path in selftest.PAGES for role in ("member", "owner")}
    pages[("/journal", "member")] = "<p><b>Paused since 22 Dec.</b></p>"
    pages[("/live", "member")] = "<p>No live data right now.</p>"
    base = {"now": NOW, "pages": pages, "names": ["Tarnwort"], "paused": NOW - 3600, "live": None, "live_file": False, "candle_age": 20.0}
    base["pages"].update(change.pop("pages", {}))
    return {**base, **change}


def failed(result):
    return {r["key"]: r["problem"] for r in result["checks"] if not r["ok"]}


def test_a_clean_state_passes_every_check():
    result = selftest.evaluate(ctx())
    assert result["passed"] == result["total"] == len(selftest.CHECKS) and not failed(result)


def test_each_review_finding_is_caught():
    assert "render" in failed(selftest.evaluate(ctx(pages={("/desk", "owner"): None})))
    assert "/analyses" in failed(selftest.evaluate(ctx(pages={("/analyses", "member"): None})))["render"]
    assert "group files" in failed(selftest.evaluate(ctx(names=None)))["names"]
    assert "/journal" in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "<p>One entry could not be shown</p>"})))["render"]
    assert "Tarnwort" in failed(selftest.evaluate(ctx(pages={("/bitcoin", "member"): "<h2>TARNWORT view</h2>"})))["names"]
    assert "names" not in failed(selftest.evaluate(ctx(pages={("/bitcoin", "owner"): "<h2>Tarnwort view</h2>"})))
    assert "/group: Tarnwort" in failed(selftest.evaluate(ctx(pages={("/group", "member-de"): "sagt Tarnwort"})))["names"]
    quiet = {("/group", "member"): "<style>.mark{border:solid}</style><nav>Market read</nav><p>Marks & Co</p>"}
    assert "names" not in failed(selftest.evaluate(ctx(names=["Mark", "solid"], pages=quiet)))  # whole words of the text only
    assert "O'Neil" in failed(selftest.evaluate(ctx(names=["O'Neil"], pages={("/group", "member"): "by O&#x27;Neil"})))["names"]
    assert "does not say so" in failed(selftest.evaluate(ctx(pages={("/journal", "member"): "<p>3 trades</p>"})))["pause"]
    assert "still running" in failed(selftest.evaluate(ctx(pages={("/journal", "member"): "Paused since x. Runner still running"})))["pause"]
    assert "pause" not in failed(selftest.evaluate(ctx(paused=None, pages={("/journal", "member"): "Runner still running"})))
    assert "24 Jan 2027" in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "Checked on 24 Jan 2027"})))["future"]
    assert "24 Jan 2027" in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "<b>checked</b> on 24 Jan 2027"})))["future"]
    assert "future" not in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "Checked on 24 Dec 2026. Will be checked on 24 Jan 2027"})))
    assert "7 min" in failed(selftest.evaluate(ctx(candle_age=420.0)))["candles"]
    assert "no candles" in failed(selftest.evaluate(ctx(candle_age=None)))["candles"]
    assert "live" in failed(selftest.evaluate(ctx(pages={("/live", "member"): "<b>-100.00 %</b>"})))


def test_an_emptied_real_money_account_may_claim_no_result():
    def problem(text, **status):
        live = {"schema": "tim-live-status/1", "stopped": True, "equity_usd": 0.4, "position": None, **status}
        return failed(selftest.evaluate(ctx(live=live, pages={("/live", "member"): text}))).get("live")

    honest = "<b>Test ended</b><small>result unknown: the balance does not show whether money was lost or taken out · start 57.05 $</small>"
    assert problem(honest) is None
    assert "99.99 %" in problem("-99.99 %") and "100.88 %" in problem("−100.88 %")
    assert "does not say" in problem("<b>Test ended</b>")
    for claim in ("-56.65 $", "-98.90 %", "The money was withdrawn", "Everything was lost", "paid out", "a loss of $57", "a gain of 3 $"):
        assert "claims" in problem(honest + f"<p>{claim}</p>"), claim
    assert problem(honest + "<p>at most 1 $ risk per trade including costs, 3 $ loss per day</p>") is None  # the page's own rules
    assert "claims" in problem(honest + "-56.65 $", position="broken")  # the page reads an unusable position as none
    # a running account, a real position and a normal loss are no findings
    assert problem("-12.30 %", stopped=False, equity_usd=50.0) is None
    assert problem("-12.30 %", position={"side": "long"}) is None


def test_an_unusable_account_file_is_a_finding_a_missing_one_is_not(tmp_path):
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.live_status_file = tmp_path / "live.json"
    assert selftest.check_live(selftest.context(server, NOW)) is None  # the page says that there is no live data
    for broken in ("{", "[]", "{}", '{"schema": "other/1"}'):
        server.live_status_file.write_text(broken, encoding="utf-8")
        assert "cannot be used" in selftest.check_live(selftest.context(server, NOW)), broken
    assert "does not say so" in failed(selftest.evaluate(ctx(pages={("/live", "member"): "<b>58.30 $</b>"})))["live"]


def test_the_real_live_page_passes_its_check(tmp_path):
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.live_status_file = tmp_path / "live.json"
    server.live_status_file.write_text(json.dumps({"schema": "tim-live-status/1", "equity_usd": 0.4, "start_equity_usd": 57.05, "stopped": True,
                                                   "position": None, "start_at": "2026-11-01T15:09:45+00:00"}), encoding="utf-8")
    context = selftest.context(server, NOW)
    assert selftest._live_ended(context["live"]) and selftest.check_live(context) is None


def test_a_broken_check_counts_as_failed_and_hides_no_other():
    result = selftest.evaluate({"now": NOW, "pages": {}, "names": [], "paused": None, "live": {"schema": "tim-live-status/1"}})  # no candle_age
    assert failed(result) == {"candles": "check failed: KeyError"}


def test_a_broken_group_file_is_a_finding_and_a_broken_run_is_shown(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.group_view_dir = tmp_path
    (tmp_path / "view.json").write_text(json.dumps({"coins": {"not": "a list"}}), encoding="utf-8")
    problems = failed(selftest.run(server, tmp_path / "selftest.json"))
    assert "/group" in problems["render"] and problems["names"] == "the group files could not be read"
    broken = selftest.run_failed(RuntimeError("x"), NOW)
    assert broken["passed"] == 0 and "run failed: RuntimeError" in selftest.box(broken, journal_active._when, journal_active._safe)


def test_the_loop_survives_a_broken_run_and_looks_again_soon_after_a_failure(monkeypatch):
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    waits, results = [], iter([RuntimeError("x"), {"passed": 5, "total": 6, "checks": []}, {"passed": 6, "total": 6, "checks": []}])

    def wait(seconds):
        waits.append(seconds)
        return len(waits) > 3  # stop after three runs

    def run(_server):
        item = next(results)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(server.desk_stop, "wait", wait)
    monkeypatch.setattr(selftest, "run", run)
    server.selftest_loop()
    assert waits == [selftest.FIRST_AFTER_S, selftest.RETRY_S, selftest.RETRY_S, selftest.EVERY_S]
    assert server.selftest == {"passed": 6, "total": 6, "checks": []}


def test_candle_age_reads_the_live_minute_stream():
    def at(seconds):
        return datetime.fromtimestamp(NOW - seconds, timezone.utc).isoformat()

    class State:
        def chart_series(self):
            return {"1m": [{"close_time": at(900)}], "15m": [{"close_time": at(30)}]}

    class Server:
        state = State()

    assert selftest._candle_age(Server(), NOW) == 900


def test_run_on_the_real_server_writes_the_result_and_only_the_owner_sees_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.group_view_dir = tmp_path
    (tmp_path / "view.json").write_text(json.dumps({"voices": [{"name": "Geheimname", "lean": "long", "note": {"de": "x", "en": "x"}}],
                                                    "coins": [], "built": time.time()}), encoding="utf-8")
    result = selftest.run(server, tmp_path / "out" / "selftest.json")
    assert json.loads((tmp_path / "out" / "selftest.json").read_text(encoding="utf-8")) == result
    problems = failed(result)
    assert "names" not in problems and "render" not in problems  # the member page hides the name, every page builds
    assert problems["candles"] == "no candles in the chart"  # an empty state is reported, not passed
    server.selftest = result
    owner, member = server.render_page("/journal", {}, True, True), server.render_page("/journal", {}, True, False)
    assert f"{result['passed']} of {result['total']} checks passed" in owner and "The chart has fresh candles: no candles" in owner
    assert "Self-test" not in member


def test_every_page_a_visitor_can_open_is_built(tmp_path, monkeypatch):
    """Until 28.12.2026 one plan's page, the logins and most German pages were not looked at."""
    from src.dashboard import public_server

    monkeypatch.chdir(tmp_path)
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.group_view_dir = tmp_path
    server.journals = lambda: {"short": {"entries": [{"id": "aaaaaa", "created_at": "2026-12-20T10:00:00+00:00", "status": "CLOSED"},
                                                     {"id": "bbbbbb", "created_at": "2026-12-19T10:00:00+00:00", "status": "CLOSED"}]},
                               "mid": {"entries": []}, "gehirn": {"entries": [{"id": "cccccc"}]}}  # the last one has no page
    pages = selftest.context(server, NOW)["pages"]
    assert all(pages.values()), [key for key, page in pages.items() if not page]
    assert {path for path, _ in pages} == set(public_server.PAGES) - {"/reading", "/name"}  # both are switched off
    assert "aaaaaa" in pages[("/journal/trade", "member, short")] and ("/journal/trade", "member, mid") not in pages
    assert {path for path, role in pages if role == "member-de"} == set(selftest.GERMAN_PAGES)
    assert ("/logins", "member") not in pages
    server.journals = lambda: {"short": {"entries": [{"id": "no such id"}]}}
    assert "/journal/trade (member, short)" in failed(selftest.evaluate(selftest.context(server, NOW)))["render"]


def test_box_before_the_first_run_and_when_all_pass():
    assert "not run yet" in selftest.box({}, journal_active._when, journal_active._safe)
    clean = selftest.box(selftest.evaluate(ctx()), journal_active._when, journal_active._safe)
    assert "6 of 6 checks passed" in clean and "Failed" not in clean
