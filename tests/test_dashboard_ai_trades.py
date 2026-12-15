from __future__ import annotations

import json

from src.dashboard import ai_trades, public_en


def _lagebild() -> dict:
    trade = {
        "id": "a1", "richtung": "SHORT", "status": "OFFEN", "einstieg": 46687.47, "stop": 47348.29, "risiko": 660.82, "note": "A",
        "gruende": ["Tages-/Wochenlinie in der Zone", "starke Zone"], "eroeffnet": "2026-12-14T16:47:15Z",
        "zone": {"low": 46600.0, "high": 46750.0, "labels": ["PDH", "VAH"]},
        "trend": {"tag": {"richtung": "AB", "ema": 48000.0}, "h4": {"richtung": "AB", "ema": 47200.0}},
        "besuch": {"von": "unten", "hoch": 46900.0, "tief": 46500.0},
        "fest": {"status": "GESCHLOSSEN", "ziele": [45696.24, 44705.01], "grund": "ZIEL_2", "ausstieg": 44705.01,
                 "geschlossen": "2026-12-15T04:08:00Z", "netto_r": 2.151},
        "laeufer": {"status": "OFFEN", "ziel_1": "2026-12-14T22:34:00Z", "ziel_1_preis": 45696.24, "stop_aktiv": 46622.11, "ziel_rest": None},
        "these": [{"zeit": "2026-12-15T10:00:00Z", "art": "gegensignal", "richtung": "LONG", "kurs": 45000.0,
                   "zone": {"low": 44900.0, "high": 45050.0, "labels": []}}],
    }
    old_skip = {"id": "b2", "richtung": "SHORT", "status": "UEBERSPRUNGEN", "grund": ai_trades.SKIPPED_RUNNING,
                "eroeffnet": "2026-12-15T12:00:00Z", "einstieg": 45500.0, "zone": {"low": 45400.0, "high": 45550.0}}
    other_skip = {"id": "c3", "richtung": "SHORT", "status": "UEBERSPRUNGEN", "grund": "kein frischer 1-Minuten-Kurs zum Einstieg",
                  "eroeffnet": "2026-12-15T13:00:00Z"}
    return {"trades": [trade, old_skip, other_skip], "bilder": [{"zeit": "2026-12-15T16:00:00Z", "lage": "SHORT"}]}


def test_running_trend_trade_is_explained_with_why_plan_and_thesis() -> None:
    html = ai_trades.section(_lagebild(), None)
    assert "TIM AI trades" in html
    assert "Both trends point down" in html and "EMA 20 at 48,000.00" in html
    assert "pushed back down" in html and "Grade A" in html and "a daily or weekly line sits in the zone" in html
    assert "target 2 reached" in html and "+2.15 R" in html
    assert "stop now at 46,622.11" in html
    # the older skipped repeat signal counts as a confirmation, the other skip does not
    assert "1 new signal(s) in the same direction, 1 against" in html
    assert "The idea still holds" in html


def test_latest_signal_against_the_trade_warns() -> None:
    state = _lagebild()
    state["trades"] = state["trades"][:1]
    html = ai_trades.section(state, None)
    assert "Careful: the latest signal points against the trade" in html


def test_trend_turned_warns() -> None:
    state = _lagebild()
    state["bilder"][-1]["lage"] = "NEUTRAL"
    assert "Warning: the trend picture is now NEUTRAL" in ai_trades.section(state, None)


def test_gehirn_trade_shows_reasons_and_closed_table() -> None:
    gehirn = {"trades": [
        {"id": "g1", "zeit_s": 1765800000, "sicherheit": 70, "satz": "Käufer halten die Zone <b>", "dafuer": ["Absorption"],
         "dagegen": ["Trend abwärts"], "beine": [{"gruppe": "KI", "richtung": "LONG", "einstieg": 45000.0, "stop": 44700.0,
                                                  "ziel": 45900.0, "status": "OFFEN"},
                                                 {"gruppe": "ZUFALL", "richtung": "SHORT", "status": "OFFEN"}]},
        {"id": "g2", "zeit_s": 1765700000, "beine": [{"gruppe": "KI", "richtung": "SHORT", "status": "ZU", "grund": "STOP",
                                                     "ende_s": 1765710000, "ende_preis": 45300.0, "netto_r": -1.07}]}]}
    html = ai_trades.section(None, gehirn)
    assert "AI judgement" in html and "Absorption" in html and "Trend abwärts" in html
    assert "&lt;b&gt;" in html and "<b>" not in html.split("Käufer")[1][:5]
    assert "Latest closed" in html and "-1.07 R" in html and "stop hit" in html


def test_empty_and_broken_inputs(tmp_path) -> None:
    assert "No TIM AI trade running right now" in ai_trades.section(None, None)
    broken = tmp_path / "x.json"
    broken.write_text("{nope", encoding="utf-8")
    assert ai_trades.load(broken) is None
    assert ai_trades.load(tmp_path / "missing.json") is None
    good = tmp_path / "g.json"
    good.write_text(json.dumps({"trades": []}), encoding="utf-8")
    assert ai_trades.load(good) == {"trades": []}


def test_journal_page_shows_ai_section_first_and_css_is_hashed() -> None:
    page = public_en.journal_page({}, ai=(_lagebild(), None))
    assert page.index("TIM AI trades") < page.index("Result so far")
    assert ".ai-card" in public_en.JOURNAL_STYLE
    assert "TIM AI trades" not in public_en.journal_page({})


def test_latest_ai_view_is_shown_when_it_waits() -> None:
    gehirn = {"trades": [], "fragen": [
        {"zeit_s": 1797300000, "kurs": 45000.0, "zone": [44900.0, 45100.0], "urteil": {"richtung": "UNGUELTIG", "grund": "x"}},
        {"zeit_s": 1797357199, "kurs": 45010.0, "zone": [44793.2, 45050.1],
         "urteil": {"richtung": "WARTEN", "sicherheit": 0.7, "satz": "Ich warte.", "dafuer": ["Kauf-Wände"], "dagegen": ["4h AB"]}}]}
    html = ai_trades.section(None, gehirn)
    assert "Latest AI view" in html and "wait, no trade" in html and "confidence 70 %" in html
    assert "Ich warte." in html and "1 zone check(s) so far, 0 trade(s)" in html
    assert "No TIM AI trade running right now" not in html
