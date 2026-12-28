"""TIM Gesamtbild: the one start view (src/dashboard/overview.py)."""
from __future__ import annotations

import json
import shutil
import subprocess
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from src.dashboard import bubble_sum, chart_live
from src.dashboard import overview as module
from src.dashboard.app import DashboardState
from src.dashboard.chart_live import KlineCache, build_live_chart
from src.dashboard.overview import MAX_WIDTH, overview, zones
from src.dashboard.pages.chart import _live_section
from src.dashboard.public_en import chart_page, english_chart_model
from src.dashboard.public_server import PublicDashboardServer
from tests.test_chart_live import NOW, fake_fetch
from tests.test_elliott import hours
from tests.test_elliott import monday as monday_levels

SCRIPT = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")


def level(group: str, tf: str, name: str, price: float, **more) -> dict:
    return {"group": group, "tf": tf, "name": name, "price": price, **more}


def model(last: float = 102.0) -> dict:
    return {
        "last": last,
        "tpo": [{"running": True, "periods": 30, "poc": 100.05, "vah": 101.0, "val": 99.0,
                 "rows": [{"price": 98.0, "count": 1}, {"price": 100.0, "count": 9}, {"price": 103.0, "count": 2}]}],
        "volume_profile": [{"running": True, "poc": 100.0, "vah": 101.0, "val": 99.0, "delta": 5.0, "total": 100.0}],
        "drawings": [level("day", "1D", "High", 98.0), level("day", "1D", "Low", 94.0), level("day", "1D", "VAH", 97.0),
                     level("day", "1D", "VAL", 95.0), level("day", "1D", "POC", 96.0), level("vwap", "1W", "VWAP", 100.1),
                     level("gamma", "Opt", "Call Wall", 110.0, key="call_wall"),
                     level("gamma", "Opt", "Put Wall", 80.0, key="put_wall", past=True)],
    }


def test_close_marks_of_several_layers_become_one_zone_and_none_is_lost():
    out = overview(model())["zones"]
    middle = next(z for z in out if "Wochenschnitt" in z["de"])
    assert middle["layers"] == ["tpo", "vp", "vwap"] and (middle["low"], middle["high"]) == (100.0, 100.1)
    assert sum(len(z["de"]) for z in out) == 11  # 5 day levels, VWAP, 4 of today, one live wall; the past wall stays out
    assert all(a["high"] < b["low"] for a, b in pairwise(out))
    assert all(len(z["de"]) == len(z["en"]) for z in out)


def test_zones_stay_narrow_and_gamma_is_never_a_line():
    ladder = zones([(100 + i / 10, 100 + i / 10, "vp", ("a", "a")) for i in range(40)], 100.0)
    assert len(ladder) > 1 and all(z["high"] - z["low"] <= 100 * MAX_WIDTH["day"] + 1e-9 for z in ladder)
    wall = next(z for z in overview(model())["zones"] if "gamma" in z["layers"])
    assert wall["high"] > wall["low"]


def test_the_sum_needs_a_clear_majority():
    up = overview(model())
    assert up["votes"] == {"auction": 1, "tpo": 1, "vp": 1, "vwap": 1, "flow": 1} and up["lean"] == 1
    mixed = overview(model(last=98.5))
    assert (mixed["up"], mixed["down"], mixed["lean"]) == (3, 2, 0)


def test_missing_data_says_nothing_instead_of_neutral():
    bare = model()
    bare["volume_profile"], bare["drawings"] = [], []
    out = overview(bare)
    assert out["votes"]["vp"] is out["votes"]["flow"] is out["votes"]["vwap"] is None
    assert out["up"] + out["down"] + out["neutral"] == 2
    assert overview({**model(), "tpo": []}) is None and overview({**model(), "last": None}) is None


def test_a_day_that_has_just_begun_does_not_count():
    young = deepcopy(model())
    young["tpo"][0]["periods"] = 2
    out = overview(young)
    assert out["day_young"] and out["votes"]["auction"] is out["votes"]["flow"] is None
    assert not any("heute" in name for z in out["zones"] for name in z["de"])


def test_chart_model_carries_it_and_a_failure_leaves_the_chart_alone(monkeypatch):
    def build(tf):
        return build_live_chart("BTCUSDT", tf, cache=KlineCache(fake_fetch()), now=NOW, liquidation_root=False)

    assert [build(tf)["overview"]["view"] for tf in ("30m", "4h", "1d")] == ["day", "week", "month"]
    json.dumps(english_chart_model(build("30m"))["overview"])
    monkeypatch.setattr(module, "overview", lambda _model: 1 / 0)
    broken = build("30m")
    assert broken["overview"] is None and broken["candles"]


@pytest.mark.parametrize("html", [chart_page("BTCUSDT", "1h"), _live_section("BTCUSDT", "1h")])
def test_both_pages_have_the_block(html):
    assert "id='tc-live-overview'" in html and "id='tc-live-overview-2'" in html


def far(seconds: int, **more) -> dict:
    """A model as on 4h (14400) or 1d (86400), price 50."""
    return {"last": 50.0, "interval_seconds": seconds, "tpo": [], "volume_profile": [], **more, "drawings": [
        level("week", "1W", "High", 48.0), level("week", "1W", "VAH", 46.0), level("week", "1W", "VAL", 43.0), level("week", "1W", "POC", 45.0),
        level("running", "1W", "POC lfd.", 49.0), level("month", "1M", "High · Vormonat 11.2026", 70.0), level("month", "1M", "VAH", 72.0),
        level("month", "1M", "VAL", 57.0), level("month", "1M", "POC", 60.0), level("quarter", "1Q", "VAH", 78.0), level("quarter", "1Q", "VAL", 58.0),
        level("tpo_month", "1M", "TVAH 11.26", 73.0), level("tpo_month", "1M", "TVAL 11.26", 56.0), level("tpo_month", "1M", "TPOC lfd.", 47.0),
        level("tpo_month", "1M", "TPOC 2 lfd.", 44.0), level("vwap", "1M", "VWAP", 48.0), level("vwap", "1Q", "VWAP", 59.0),
        level("structure", "4h", "Strong High", 55.0, open=True), level("structure", "4h", "BOS ↓", 60.0, finished=True)]}


def test_4h_looks_at_the_week_and_the_day_chart_at_month_and_quarter():
    flow = [{"delta": 5.0, "total": 100.0}] * 2
    week = overview(far(14400, volume_profile=flow))
    assert week["view"] == "week" and week["votes"] == {"auction": 1, "tpo": -1, "vp": 1, "vwap": 1, "flow": 1, "structure": -1}
    month = overview(far(86400))
    assert month["view"] == "month" and month["votes"] == {"auction": -1, "tpo": -1, "vp": 0, "vwap": -1, "flow": None, "structure": -1}
    assert month["lean"] == -1 and not month["day_young"]
    names = {name for z in month["zones"] for name in z["de"]}
    assert "Hoch Vormonat" in names and "Hoch Vorwoche" not in names  # the name carries the month, the mark is found anyway


def test_the_day_chart_weighs_the_days_with_stored_trades():
    """Net 8 bought of 100 traded on the two days that have trades; the third candle has none and does not count."""
    candles = [{"time": t, "volume": 50.0} for t in (0, 86400)] + [{"time": 172800, "volume": 9000.0}]
    assert overview(far(86400, candles=candles, cvd={"spot": [[0, 3.0], [86400, 8.0]], "perp": []}))["votes"]["flow"] == 1
    assert overview(far(86400, candles=candles, cvd={"spot": [[0, 3.0], [86400, 1.0]], "perp": []}))["votes"]["flow"] == 0


def test_every_timeframe_view_carries_order_flow():
    rows = {row.split("'")[1][4:]: row for row in SCRIPT.splitlines() if "part: 'byTime'" in row}
    assert all("'delta'" in row and "'oi'" in row for row in rows.values())
    assert [name for name, row in rows.items() if "'bubbles'" in row] == ["quarter", "hour", "four"]


def test_untouched_pocs_are_marks_of_the_day_and_the_week():
    near = model()
    near["drawings"] += [level("naked", "1D", "nPOC 22.12.", 90.0), level("naked", "1D", "tPOC 22.12.", 90.05)]
    zone = next(z for z in overview(near)["zones"] if "Offener Schwerpunkt 22.12." in z["de"])
    assert zone["layers"] == ["tpo", "vp"] and zone["en"] == ["Untouched POC 22.12.", "Untouched TPO POC 22.12."]


def test_a_poor_high_is_still_a_high():
    poor = model()
    poor["drawings"][0]["name"] = "High (poor)"
    assert any("Hoch gestern" in z["de"] for z in overview(poor)["zones"])


def test_a_coin_without_levels_has_no_overview():
    assert overview({"last": 5.0, "interval_seconds": 86400, "drawings": []}) is None


def test_every_mark_of_the_far_views_is_a_drawing_the_chart_really_makes():
    """A renamed level would silently vanish from the overview."""
    drawn = {(d["group"], d["tf"], module._name(d)) for tf in ("4h", "1d") for d in build_live_chart(
        "BTCUSDT", tf, cache=KlineCache(fake_fetch()), now=NOW, liquidation_root=False)["drawings"]}
    missing = {key[1:] for view in ("week", "month") for key in module.MARKS[view]} - drawn
    # The test candles reach back less than a quarter, and on their Monday evening Monday is not over yet: a day later it is.
    start = datetime(2026, 10, 24, tzinfo=UTC)
    after = {("monday", "", name) for name in monday_levels(hours(start, 72), start + timedelta(days=3, hours=1))}
    assert not {key for key in missing if key[1] != "1Q"} - after, missing


def test_the_menu_is_sorted_by_time_and_topic_and_no_layout_is_gone():
    start = SCRIPT[SCRIPT.index("const START_V2"):SCRIPT.index("function activeLayout()")]
    assert "=== 'tim:read'" in start and "removeItem" in start and "own:" not in start
    rows = [row for row in SCRIPT.splitlines() if "{ id: 'tim:" in row]
    assert len(rows) == 32  # the 22 from before, the overview, four by time and auction, VWAP, Elliott, structure, Monkey Bands
    by = {part: [row.split("'")[1][4:] for row in rows if f"part: '{part}'" in row] for part in ("start", "byTime", "byTopic")}
    assert by == {"start": ["overview"], "byTime": ["quarter", "hour", "four", "daily"],
                  "byTopic": ["auction", "tpo", "vp", "vwap", "orderflow", "footprint", "monkey", "elliott", "structure", "gex", "positioning", "macro"]}
    assert all("clean: true" in row for row in rows if "part:" in row)  # only its own subject
    for target in SCRIPT[SCRIPT.index("const OVER_LAYERS"):].split("]];")[0].split("'tim:")[1:]:
        assert target.split("'")[0] in by["byTopic"]
    assert "Beschreibt nur die Lage, kein Signal." in SCRIPT and "Describes the situation, not a signal." in SCRIPT


MENU_CHECK = """
const { chromium } = require('playwright'), base = process.argv[1];
(async () => {
  const browser = await chromium.launch(), page = await browser.newPage(), seen = {}, menu = '#tc-live-layout';
  const now = () => page.evaluate(() => [document.querySelector('#tc-live-layout').value, document.querySelector('#tc-live').dataset.tf]);
  const open = async path => { await page.goto(base + path); await page.waitForSelector(menu); return now(); };
  await open('/chart?symbol=BTCUSDT&tf=1h');
  seen.mixed = await page.locator(menu + ' option[value="tim:pro"]').count();
  await page.selectOption(menu, 'tim:four');
  await page.waitForSelector("a[data-tf='4h'].tc-tab--active");
  seen.coin = await page.getAttribute("a[data-symbol='ETHUSDT']", 'href');
  await page.click("a[data-tf='3m']");
  await page.waitForSelector("a[data-tf='3m'].tc-tab--active");
  seen.nasdaq = await page.getAttribute("a[data-symbol='NDX']", 'href');  // no 3m candles there: keeps the last one it has
  await page.selectOption(menu, 'tim:four');
  await page.waitForSelector("a[data-tf='4h'].tc-tab--active");
  seen.saved = await open('/chart?symbol=BTCUSDT');
  seen.address = await open('/chart?symbol=BTCUSDT&tf=1d');
  seen.none = await open('/chart?symbol=BTCUSDT&tf=30m');
  await browser.close();
  console.log(JSON.stringify(seen));
})().catch(error => { console.error(error); process.exit(1); });
"""


def test_browser_the_name_of_a_view_by_time_fits_the_candles(monkeypatch):
    if not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, timeout=30, check=False).returncode:
        pytest.skip("node with playwright not installed")
    monkeypatch.setattr(chart_live, "CACHE", KlineCache(fake_fetch()))
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.start()
    try:
        result = subprocess.run(["node", "-e", MENU_CHECK, f"http://127.0.0.1:{server.httpd.server_address[1]}"],
                                capture_output=True, text=True, timeout=120, check=False)
    finally:
        server.stop()
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"mixed": 0, "coin": "/chart?symbol=ETHUSDT&tf=4h", "nasdaq": "/chart?symbol=NDX&tf=4h",
                                         "saved": ["tim:four", "4h"],
                                         "address": ["tim:daily", "1d"], "none": ["tim:overview", "30m"]}


def test_a_page_with_its_own_layout_keeps_the_way_back_to_it():
    rule = SCRIPT[SCRIPT.index("function listed("):SCRIPT.index("function matchTimeframe()")]
    assert "item.id === START_LAYOUT" in rule and "hasTabs()" in rule and "symbol === 'USDTD'" in rule


SLOT_CHECK = """
const { chromium } = require('playwright'), base = process.argv[1];
(async () => {
  const browser = await chromium.launch(), page = await browser.newPage();
  await page.addInitScript(() => {
    let real;  // keep both charts (candles and the windows below) reachable
    window.charts = [];
    Object.defineProperty(window, 'LightweightCharts', { configurable: true, get: () => real, set: lib => {
      real = { ...lib, createChart: (...args) => { const chart = lib.createChart(...args); window.charts.push(chart); return chart; } };
    } });
  });
  await page.route('**/api/chart/live*', async route => {
    const answer = await route.fetch(), model = await answer.json(), bars = model.candles, step = model.interval_seconds;
    const at = bars.length - 40, price = bars[at].close, flip = { group: 'gamma', tf: 'Opt', name: 'Gamma Flip', label: 'Gamma Flip', key: 'flip', past: true, color: '#ffb020', style: 'solid' };
    for (let i = 0; i < 6; i += 1) model.drawings.push({ ...flip, t1: bars[at + i].time, t2: bars[at + i + 1].time, p1: price + i, p2: price + i });
    model.drawings.push({ ...flip, past: false, key: 'other', group: 'day', t1: bars[at].time + step / 3, t2: bars[at + 20].time + step / 2, p1: price, p2: price });
    model.drawings.push({ ...flip, past: false, key: 'early', group: 'day', t1: bars[0].time - 5 * step, t2: bars[at].time, p1: price, p2: price });
    await route.fulfill({ response: answer, json: model });
  });
  await page.goto(base + '/chart?symbol=BTCUSDT&tf=1h');
  await page.waitForFunction(() => document.querySelector('#tc-live-status').textContent && window.charts.length > 1);
  await page.selectOption('#tc-live-layout', 'tim:hour');
  await page.waitForTimeout(500);
  const slots = await page.evaluate(async () => {
    const { candles } = await (await fetch('/api/chart/live?symbol=BTCUSDT&tf=1h&market=spot')).json(), scale = window.charts[0].timeScale();
    return [candles.length, 1 + scale.coordinateToLogical(scale.timeToCoordinate(candles[candles.length - 1].time))];
  });
  await browser.close();
  console.log(JSON.stringify(slots));
})().catch(error => { console.error(error); process.exit(1); });
"""


def test_browser_lines_never_push_the_candles_away_from_the_windows_below(monkeypatch):
    if not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, timeout=30, check=False).returncode:
        pytest.skip("node with playwright not installed")
    monkeypatch.setattr(chart_live, "CACHE", KlineCache(fake_fetch()))
    server = PublicDashboardServer(DashboardState(), "127.0.0.1", 0)
    server.start()
    try:
        result = subprocess.run(["node", "-e", SLOT_CHECK, f"http://127.0.0.1:{server.httpd.server_address[1]}"],
                                capture_output=True, text=True, timeout=120, check=False)
    finally:
        server.stop()
    assert result.returncode == 0, result.stdout + result.stderr
    candles, place = json.loads(result.stdout)
    assert candles > 100 and place == candles  # the newest candle sits in the place of its number


def test_summed_bubbles_are_english_on_the_english_page():
    found = [{"time": 1000.0, "end": 1120.0, "price": 100.0, "quantity": 618.0, "orders": 15, "biggest": 215.4, "side": side} for side in (1, -1)]
    shown = english_chart_model({"drawings": bubble_sum.drawings(found, 2000.0)})["drawings"]
    assert [d["label"] for d in shown] == ["618 bought", "618 sold"]
    assert shown[0]["note"] == "15 large market orders within 2 min at one price, 618 BTC together (largest 215); display, not a signal"
