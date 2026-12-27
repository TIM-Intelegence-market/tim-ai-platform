"""Text summary of TIM's analysis on the chart pages (German Control Center, public English view)."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

from src.dashboard.analysis_summary import build_summary, level_en, render_de, render_en
from tests.test_structure_plan import _c, _runtime_series

NOW = datetime(2026, 10, 24, 14, 0, 30, tzinfo=timezone.utc)


def _trending_series(step: float = 20.0) -> dict:
    """30m and 1h candles that climb in waves: the structure turns up and breaks higher."""
    end = datetime(2026, 10, 24, 14, 0, tzinfo=timezone.utc)
    series = {}
    for tf, seconds in (("30m", 1800), ("1h", 3600)):
        start = end - timedelta(seconds=seconds * 500)
        rows, price = [], 80000.0
        for i in range(500):
            close = 80000.0 + step * i + 300 * math.sin(i / 6)
            rows.append(_c(tf, start + timedelta(seconds=seconds * i), seconds, price, max(price, close) + 5, min(price, close) - 5, close))
            price = close
        series[tf] = rows
    return series


def _straight_series(count: int) -> dict:
    """Closed, strictly rising 30m and 1h candles without any swing high or low."""
    end = NOW - timedelta(minutes=30)
    result = {}
    for tf, seconds in (("30m", 1800), ("1h", 3600)):
        start = end - timedelta(seconds=seconds * count)
        rows = []
        for i in range(count):
            price = 80000.0 + i * 10.0
            rows.append(_c(tf, start + timedelta(seconds=seconds * i), seconds, price - 2, price + 2, price - 5, price))
        result[tf] = rows
    return result


def _plans() -> dict:
    return {
        "short": [{"status": "FILLED", "direction": "LONG", "entry": 79900.0, "fill_price": 79910.0, "stop": 79500.0},
                  {"status": "OPEN", "direction": "SHORT", "entry": 80500.0, "stop": 80900.0},
                  {"status": "OPEN", "direction": "LONG", "entry": 70000.0, "stop": 69000.0, "excluded": True},
                  {"status": "CLOSED", "direction": "LONG", "entry": 79000.0, "stop": 78500.0}],
        "level": [{"status": "OPEN", "direction": "LONG", "entry": 79000.0, "stop": 78500.0}],  # retired rule: not summarised
    }


def test_no_candles_gives_no_summary_but_a_clear_text():
    summary = build_summary({}, {}, NOW)
    assert summary["available"] is False and summary["paper_only"] is True
    assert "keine Zusammenfassung" in render_de(summary)
    assert "no summary" in render_en(summary)


def test_summary_facts_come_from_the_series_and_journals():
    summary = build_summary(_runtime_series(), _plans(), NOW)
    assert summary["available"] and not summary["stale"]
    assert summary["last_close_time"] == "2026-10-24T14:00:00+00:00"
    assert summary["bias"] in {"LONG", "SHORT", "NEUTRAL", "UNKNOWN"}
    above, below = summary["levels"]["above"], summary["levels"]["below"]
    assert all(item["price"] > summary["last"] for item in above) and all(item["price"] < summary["last"] for item in below)
    assert [i["price"] for i in above] == sorted(i["price"] for i in above)
    assert [i["price"] for i in below] == sorted((i["price"] for i in below), reverse=True)
    assert all(not item["label"].startswith(("Asia", "London", "New York", "IB")) for item in above + below)
    # Only waiting and running plans of the active journals; the fill price wins over the plan's entry.
    assert [(p["status"], p["direction"], p["entry"]) for p in summary["plans"]] == [("FILLED", "LONG", 79910.0), ("OPEN", "SHORT", 80500.0)]


def test_structure_follows_the_chart_bos_mss():
    from src.dashboard.chart_live import market_structure
    from src.dashboard.chart_model import analytical_series, clean_candles

    series = _trending_series()
    summary = build_summary(series, {}, NOW)
    rows = {row["timeframe"]: row for row in summary["structure"]}
    candles = clean_candles(analytical_series(series, NOW)["30m"], "30m")
    expected = market_structure(candles, "30m")
    assert rows["30m"]["trend"] == expected["trend"] == "UP"
    assert rows["30m"]["last_event"]["kind"] == expected["events"][-1]["kind"]
    assert rows["30m"]["protected"] == round(expected["protected"]["price"], 2)
    assert "<b>30m</b> aufwärts" in render_de(summary) and "<b>30m</b> up" in render_en(summary)
    # Price above every main level: said so, not left blank.
    assert summary["levels"]["above"] == []
    assert "keins (Kurs über allen Hauptleveln)" in render_de(summary) and "none (price above all main levels)" in render_en(summary)


def test_bias_and_weekly_confirmation_come_from_the_session_map(monkeypatch):
    from src.dashboard import analysis_summary, session_map
    from src.dashboard.chart_model import analytical_series

    series = _runtime_series()
    prep = session_map.build_session_map(analytical_series(series, NOW), NOW)
    expected = prep.get("bias") or {}
    # The chart structure pretends the opposite; the summary must still use session_map's bias.
    trend = "DOWN" if expected.get("bias") == "LONG" else "UP"
    monkeypatch.setattr(analysis_summary, "_structure", lambda *args, **kwargs: [
        {"timeframe": "1d", "trend": trend, "last_event": None},
        {"timeframe": "4h", "trend": trend, "last_event": None},
    ])
    summary = build_summary(series, {}, NOW)
    assert summary["bias"] == (expected.get("bias") or "UNKNOWN")
    assert summary["weekly_confirms"] == bool(expected.get("weekly_confirms"))
    assert not hasattr(analysis_summary, "_bias_from_structure")


def test_bias_sentence_names_method_and_states(monkeypatch):
    from src.dashboard import session_map

    cases = [
        ({"1D": "UP", "4h": "UP", "1W": "UP"}, "LONG", True,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): Long-Bias (1D und 4h aufwärts), Woche bestätigt.",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): long bias (1D and 4h up), week confirms."),
        ({"1D": "DOWN", "4h": "DOWN", "1W": "DOWN"}, "SHORT", True,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): Short-Bias (1D und 4h abwärts), Woche bestätigt.",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): short bias (1D and 4h down), week confirms."),
        ({"1D": "UP", "4h": "DOWN", "1W": "UNKNOWN"}, "NEUTRAL", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): kein klarer Bias, 1D und 4h uneins (1D aufwärts, 4h abwärts).",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): no clear bias, 1D and 4h disagree (1D up, 4h down)."),
        ({"1D": "UP", "4h": "RANGE", "1W": "UNKNOWN"}, "NEUTRAL", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): kein klarer Bias, einer von beiden ohne klaren Trend (1D aufwärts, 4h ohne klaren Trend).",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): no clear bias, one of them without a clear trend (1D up, 4h without a clear trend)."),
        ({"1D": "RANGE", "4h": "DOWN", "1W": "UNKNOWN"}, "NEUTRAL", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): kein klarer Bias, einer von beiden ohne klaren Trend (1D ohne klaren Trend, 4h abwärts).",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): no clear bias, one of them without a clear trend (1D without a clear trend, 4h down)."),
        ({"1D": "RANGE", "4h": "RANGE", "1W": "UP"}, "NEUTRAL", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): kein klarer Bias, 1D und 4h ohne klaren Trend.",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): no clear bias, 1D and 4h without a clear trend."),
        ({"1D": "UNKNOWN", "4h": "UP", "1W": "UP"}, "UNKNOWN", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): Bias unbekannt (1D noch nicht bestimmbar, 4h aufwärts).",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): bias unknown (1D not yet determinable, 4h up)."),
        ({"1D": "UNKNOWN", "4h": "UNKNOWN", "1W": "UNKNOWN"}, "UNKNOWN", False,
         "Übergeordnet (Trend-Bias aus den letzten Hochs und Tiefs, 1D und 4h): Bias unbekannt (1D noch nicht bestimmbar, 4h noch nicht bestimmbar).",
         "Higher timeframes (trend bias from the last highs and lows, 1D and 4h): bias unknown (1D not yet determinable, 4h not yet determinable)."),
    ]
    for states, bias, weekly, de_sentence, en_sentence in cases:
        def fake_map(series, now, profiles=None, _states=states):
            return {"profile_source": "Kerzen-Schätzung", "bias": session_map.htf_bias(_states),
                    "htf": {label: {"state": state} for label, state in _states.items()},
                    "location": {"state": "UNKNOWN"}, "value_context": {"state": "UNKNOWN", "playbook": []},
                    "levels": []}

        monkeypatch.setattr(session_map, "build_session_map", fake_map)
        summary = build_summary(_runtime_series(), {}, NOW)
        assert summary["bias"] == bias and summary["weekly_confirms"] is weekly
        de, en = render_de(summary), render_en(summary)
        assert de_sentence in de, (states, de_sentence)
        assert en_sentence in en, (states, en_sentence)
    assert "Struktur je Zeitrahmen (BOS/MSS wie im Chart, nur per Schlusskurs). Das ist eine andere Messung als der Trend-Bias oben und darf davon abweichen:" in de
    assert "Structure per timeframe (BOS/MSS as drawn in the chart, closes only). This is a different measurement from the trend bias above and may differ from it:" in en


def test_unknown_bias_says_not_yet_determinable_not_too_few_candles():
    from src.dashboard import session_map

    for count in (60, 2):
        series = _straight_series(count)
        info = session_map.structure(series["1h"])
        bias = session_map.htf_bias({"1D": info["state"], "4h": info["state"], "1W": info["state"]})
        assert info["state"] == "UNKNOWN" and bias["bias"] == "UNKNOWN"
        summary = build_summary(series, {}, NOW)
        assert summary["htf"]["1D"] == "UNKNOWN" and summary["htf"]["4h"] == "UNKNOWN"
        assert summary["bias"] == "UNKNOWN"
        for render, phrase, old in ((render_de, "noch nicht bestimmbar", "zu wenig"),
                                    (render_en, "not yet determinable", "too few")):
            lead = re.search(r"<p class='tc-summary__lead'>(.*?)</p>", render(summary)).group(1)
            assert phrase in lead and old not in lead


def test_stale_data_is_flagged():
    summary = build_summary(_runtime_series(), {}, NOW + timedelta(hours=3))
    assert summary["stale"]
    assert "Daten veraltet" in render_de(summary) and "data is stale" in render_en(summary)


def test_texts_in_both_languages():
    summary = build_summary(_runtime_series(), _plans(), NOW)
    de, en = render_de(summary), render_en(summary)
    assert "Was TIM gerade sagt" in de and "keine Empfehlung" in de and "1 läuft (LONG 15m ab 79.910)" in de
    assert "1 wartet auf den Einstieg (SHORT 15m ab 80.500)" in de
    assert "What TIM's analysis says now" in en and "not advice" in en and "1 running (LONG 15m from 79,910)" in en
    assert "16:00 CEST" in en  # 24.10. is still summer time in Berlin
    visible = re.sub(r"<[^>]+>", " ", en)
    for word in ("Vortag", "Vorwoche", "heute", "Woche ", "Struktur", "läuft", "aufwärts", "abwärts", "Kurs", "über", "unter "):
        assert word not in visible
    assert "No open paper plans" in render_en(build_summary(_runtime_series(), {}, NOW))


def test_value_context_and_playbook_in_both_languages():
    summary = build_summary(_runtime_series(), _plans(), NOW)
    summary["value_context"] = {"state": "HIGHER", "playbook": [
        {"direction": "LONG", "entry": [{"label": "Vortag VAH", "price": 80500.0}, {"label": "Vortag POC", "price": 80200.0}],
         "invalid": {"label": "Vortag VAL", "price": 79900.0}, "target": {"label": "naked POC 20.10.", "price": 81500.0}, "picky": False}]}
    de, en = render_de(summary), render_en(summary)
    assert "Value höher" in de and "<b>LONG</b> am Vortag VAH 80.500 oder Vortag POC 80.200, ungültig Vortag VAL 79.900, Ziel naked POC 20.10. 81.500" in de
    assert "Absorption" in de
    assert "value higher" in en and "<b>LONG</b> at Prior day VAH 80,500 or Prior day POC 80,200, invalid Prior day VAL 79,900" in en
    summary["value_context"] = {"state": "INSIDE", "playbook": [
        {"direction": "SHORT", "entry": [{"label": "Vortag VAH", "price": 80500.0}], "invalid": {"label": "über Vortag VAH angenommen", "price": 80500.0},
         "target": {"label": "Vortag POC", "price": 80200.0}, "picky": False}]}
    visible = re.sub(r"<[^>]+>", " ", render_en(summary))
    for word in ("Vortag", "über", "angenommen", "Ziel", "ungültig"):
        assert word not in visible
    live = build_summary(_runtime_series(), _plans(), NOW)["value_context"]
    assert live["state"] in {"HIGHER", "OVERLAP_HIGHER", "INSIDE", "OVERLAP_LOWER", "LOWER", "WIDER", "EARLY", "UNKNOWN"}


def test_level_labels_in_english():
    assert level_en("PDH · Vortag Hoch · Poor High") == "PDH (prior day high) · Poor High"
    assert level_en("Vortag POC · Vorwoche POC") == "Prior day POC · Prior week POC"
    assert level_en("heute POC (laufend)") == "Today POC (running)"
    assert level_en("naked POC 23.10.") == "naked POC 23.10."


def test_chart_pages_show_the_summary(tmp_path, monkeypatch):
    from src.dashboard import chart_live
    from src.dashboard.pages.chart import render_chart_page
    from src.dashboard.public_server import PublicDashboardServer
    from src.dashboard.state import DashboardState
    from tests.test_chart_live import fake_fetch

    monkeypatch.setattr(chart_live, "CACHE", chart_live.KlineCache(fake_fetch()))
    state = DashboardState()
    state.plan_journal_path = tmp_path / "tim.json"
    page = render_chart_page(state, symbol="ETHUSDT")
    assert "data-summary='analysis_summary/1'" in page and "Was TIM gerade sagt" in page
    public = PublicDashboardServer(state, "127.0.0.1", 0)
    html = public.render_page("/chart", {"symbol": "BTCUSDT"})
    assert "What TIM's analysis says now" in html and "Was TIM" not in html
    # A broken summary only hides itself.
    monkeypatch.setattr("src.dashboard.analysis_summary.build_summary", lambda *a, **k: 1 / 0)
    assert "What TIM's analysis says now" not in public.render_page("/chart", {"symbol": "BTCUSDT"})
    assert "Zusammenfassung nicht verfügbar" in render_chart_page(state, symbol="ETHUSDT")


def test_no_waiting_claim_while_paper_trading_is_paused(tmp_path, monkeypatch):
    from src.dashboard import analysis_summary, paper_pause

    assert "wartet" in analysis_summary._plan_text([], True)
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", tmp_path / "PAPIER_AUS")
    paper_pause.PAUSE_FILE.write_text("")
    assert analysis_summary._plan_text([], True) == "Papierhandel ist pausiert."
    assert analysis_summary._plan_text([], False) == "Paper trading is paused."
    plan = {"status": "FILLED", "direction": "LONG", "name": "x", "entry": 1.0}
    assert analysis_summary._plan_text([plan], False) == "Paper trading is paused. Open plans from before: 1, not followed right now."
