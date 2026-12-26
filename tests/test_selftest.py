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
    base = {"now": NOW, "pages": pages, "names": ["Broncx"], "paused": NOW - 3600, "candle_age": 20.0}
    base["pages"].update(change.pop("pages", {}))
    return {**base, **change}


def failed(result):
    return {r["key"]: r["problem"] for r in result["checks"] if not r["ok"]}


def test_a_clean_state_passes_every_check():
    result = selftest.evaluate(ctx())
    assert result["passed"] == result["total"] == len(selftest.CHECKS) and not failed(result)


def test_each_review_finding_is_caught():
    assert "render" in failed(selftest.evaluate(ctx(pages={("/desk", "owner"): None})))
    names = failed(selftest.evaluate(ctx(pages={("/group", "member"): "<p>says <b>bron</b>cx</p>"})))
    assert "names" not in names  # tags split the word on purpose: only readable text counts
    assert "Broncx" in failed(selftest.evaluate(ctx(pages={("/bitcoin", "member"): "<h2>BRONCX view</h2>"})))["names"]
    assert "names" not in failed(selftest.evaluate(ctx(pages={("/bitcoin", "owner"): "<h2>Broncx view</h2>"})))
    assert "does not say so" in failed(selftest.evaluate(ctx(pages={("/journal", "member"): "<p>3 trades</p>"})))["pause"]
    assert "still running" in failed(selftest.evaluate(ctx(pages={("/journal", "member"): "Paused since x. Runner still running"})))["pause"]
    assert "pause" not in failed(selftest.evaluate(ctx(paused=None, pages={("/journal", "member"): "Runner still running"})))
    assert "24 Jan 2027" in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "Checked on 24 Jan 2027"})))["future"]
    assert "future" not in failed(selftest.evaluate(ctx(pages={("/journal", "owner"): "Checked on 24 Dec 2026, Check planned for 24 Jan 2027"})))
    assert "7 min" in failed(selftest.evaluate(ctx(candle_age=420.0)))["candles"]
    assert "no candles" in failed(selftest.evaluate(ctx(candle_age=None)))["candles"]
    assert "live" in failed(selftest.evaluate(ctx(pages={("/live", "member"): "<b>-100.00 %</b>"})))


def test_a_broken_check_counts_as_failed_and_hides_no_other():
    result = selftest.evaluate({"now": NOW, "pages": {}, "names": [], "paused": None})  # no candle_age
    assert failed(result) == {"candles": "check failed: KeyError"}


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


def test_box_before_the_first_run_and_when_all_pass():
    assert "not run yet" in selftest.box({}, journal_active._when, journal_active._safe)
    clean = selftest.box(selftest.evaluate(ctx()), journal_active._when, journal_active._safe)
    assert "6 of 6 checks passed" in clean and "Failed" not in clean
