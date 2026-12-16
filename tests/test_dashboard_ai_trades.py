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
    assert "moved to 46,622.11 (entry plus costs)" in html and "not a guarantee" in html
    # old file (no thesis field): the skipped repeat signal counts as a confirmation, the other skip does not
    assert "1 new signal(s) in the same direction, 0 against" in html and "only recorded" not in html
    assert "The idea still holds" in html


def _new_format(*checks: dict) -> dict:
    state = _lagebild()
    state["trades"][0]["these"] = list(checks)
    return state


AGAINST = {"zeit": "2026-12-15T10:00:00Z", "art": "gegensignal", "richtung": "LONG", "kurs": 45000.0,
           "zone": {"low": 44900.0, "high": 45050.0, "labels": []}}
SAME = {"zeit": "2026-12-15T10:00:00Z", "art": "bestaetigt", "richtung": "SHORT", "kurs": 44900.0}


def test_latest_signal_against_the_trade_warns_in_processing_order() -> None:
    html = ai_trades.section(_new_format(SAME, AGAINST), None)  # same second: the stored order decides
    assert "Careful: the latest signal points against the trade" in html
    assert "2 new signal(s) in the same direction, 1 against" in html  # the old skip plus the new check
    assert "The idea still holds" in ai_trades.section(_new_format(AGAINST, SAME), None)


def test_unknown_trend_picture_gives_no_verdict() -> None:
    state = _lagebild()
    state["bilder"] = []
    html = ai_trades.section(state, None)
    assert "trend picture unknown" in html and "The idea still holds" not in html


def test_broken_record_hides_only_itself() -> None:
    state = _lagebild()
    state["trades"][0]["fest"]["ziele"] = [1]
    state["trades"].append({**_lagebild()["trades"][0], "id": "z9", "zeit": 10**30})
    html = ai_trades.section(state, {"trades": [{"zeit_s": 10**30, "beine": [{"gruppe": "KI", "status": "OFFEN"}]}]})
    assert "could not be shown" in html and "TIM AI trades" in html


def test_trend_turned_warns() -> None:
    state = _lagebild()
    state["bilder"][-1]["lage"] = "NEUTRAL"
    assert "Warning: the trend picture is now NEUTRAL" in ai_trades.section(state, None)


def test_gehirn_trade_shows_reasons_and_closed_table() -> None:
    gehirn = {"trades": [
        {"id": "g1", "zeit_s": 1765800000, "sicherheit": 70, "satz": "Käufer halten die Zone <b>", "dafuer": ["Absorption"],
         "dagegen": ["Trend abwärts"], "richtung": "<x' onmouseover='y>", "beine": [{"gruppe": "KI", "richtung": "LONG", "einstieg": 45000.0, "stop": 44700.0,
                                                  "ziel": 45900.0, "status": "OFFEN"},
                                                 {"gruppe": "ZUFALL", "richtung": "SHORT", "status": "OFFEN"}]},
        {"id": "g2", "zeit_s": 1765700000, "beine": [{"gruppe": "KI", "richtung": "SHORT", "status": "ZU", "grund": "STOP",
                                                     "ende_s": 1765710000, "ende_preis": 45300.0, "netto_r": -1.07}]}]}
    html = ai_trades.section(None, gehirn)
    assert "AI judgement" in html and "Absorption" in html and "Trend abwärts" in html
    assert "&lt;b&gt;" in html and "onmouseover='y" not in html and "<b>" not in html.split("Käufer")[1][:5]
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


def test_journal_page_shows_ai_section_first_and_csp_hashes_the_served_style() -> None:
    import base64
    import hashlib
    import re

    page = public_en.journal_page({}, ai=(_lagebild(), None))  # start page: active methods, then the open trades
    assert page.index("Strategies running now") < page.index("Open trades and the AI's latest view") and "Result so far" not in page
    style = re.search(r"<style>(.*?)</style>", page, re.DOTALL).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"'sha256-{digest}'" in public_en.journal_csp() and ".ai-card" in style
    assert "TIM AI trades" not in public_en.journal_page({}) and "Strategies running now" not in public_en.journal_page({})


def test_latest_ai_view_is_shown_when_it_waits() -> None:
    gehirn = {"trades": [], "fragen": [
        {"zeit_s": 1797300000, "kurs": 45000.0, "zone": [44900.0, 45100.0], "urteil": {"richtung": "UNGUELTIG", "grund": "x"}},
        {"zeit_s": 1797357199, "kurs": 45010.0, "zone": [44793.2, 45050.1],
         "urteil": {"richtung": "WARTEN", "sicherheit": 0.7, "satz": "Ich warte.", "dafuer": ["Kauf-Wände"], "dagegen": ["4h AB"]}}]}
    html = ai_trades.section(None, gehirn)
    assert "Latest AI view" in html and "wait, no trade" in html and "confidence 70 %" in html
    assert "Ich warte." in html and "1 zone check(s) so far, 0 trade(s)" in html
    assert "No TIM AI trade running right now" not in html


def test_direction_text_cannot_break_out_of_the_class_attribute() -> None:
    gehirn = {"trades": [{"zeit_s": 1765800000, "beine": [{"gruppe": "KI", "richtung": "x' onmouseover='y", "status": "OFFEN"}]}]}
    html = ai_trades.section(None, gehirn)
    assert "onmouseover='y" not in html


def test_old_trade_keeps_its_history_after_the_first_new_check() -> None:
    state = _new_format(AGAINST)
    del state["trades"][0]["trend"]  # opened before the thesis check
    html = ai_trades.section(state, None)
    assert "1 new signal(s) in the same direction, 1 against" in html and "only recorded from 15 Dec" in html


def test_new_skip_records_are_not_counted_twice() -> None:
    state = _new_format(SAME)
    state["trades"][1]["these"] = []  # skip written by the new code: its signal is already in the thesis list
    assert "1 new signal(s) in the same direction, 0 against" in ai_trades.section(state, None)


def test_wrong_types_never_break_the_page() -> None:
    for lagebild, gehirn in (({"trades": 1, "bilder": {"x": 1}}, None), (None, {"trades": [{"beine": 1}], "fragen": 3}),
                             ({"trades": [{"status": "GESCHLOSSEN", "fest": 1}]}, None)):
        assert "TIM AI trades" in ai_trades.section(lagebild, gehirn)


def test_old_skip_in_the_same_second_belongs_to_the_trade_before_it() -> None:
    state = _lagebild()
    state["trades"][1]["eroeffnet"] = state["trades"][0]["eroeffnet"]
    assert len(ai_trades.checks(state["trades"][0], state["trades"])) == 1
    later = {**state["trades"][0], "id": "n1", "eroeffnet": "2026-12-15T11:00:00Z"}  # a newer same-side trade owns later skips
    trades = [state["trades"][0], later, state["trades"][1]]
    assert ai_trades.checks(trades[0], trades) == [] and len(ai_trades.checks(later, trades)) == 1


def test_old_trade_without_any_check_still_says_signals_were_not_recorded() -> None:
    state = _lagebild()
    state["trades"] = state["trades"][:1]
    del state["trades"][0]["trend"]
    assert "0 against" in (html := ai_trades.section(state, None)) and "only recorded from 15 Dec" in html


def test_broken_ai_leg_does_not_hide_the_trend_card() -> None:
    html = ai_trades.section(_lagebild(), {"trades": [{"beine": 1}]})
    assert "Trend trade" in html and "could not be read" not in html


def test_broken_records_do_not_steal_or_add_confirmations() -> None:
    state = _lagebild()
    for broken in ({"richtung": "SHORT"}, {"richtung": "SHORT", "status": "GESCHLOSSEN", "eroeffnet": "2026-12-15T11:00:00Z"}):
        trades = [state["trades"][0], broken, state["trades"][1]]
        assert len(ai_trades.checks(trades[0], trades)) == 1
    for bad in (None, False):
        no_time = {**state["trades"][1], "eroeffnet": bad}
        assert ai_trades.checks(trades[0], [trades[0], no_time]) == []
