from __future__ import annotations

import json

from src.dashboard import journal_active, public_en

NOW = 1797380000.0  # 16 Dec 2026, shortly after midnight


def _sniper_text() -> str:
    rows = [
        {"kind": "signal", "variant": "HAUPT", "hash": "s1", "at_ms": 1797300000000},
        {"kind": "signal", "variant": "V1_NAH", "hash": "x1", "at_ms": 1797300000000},
        {"kind": "ergebnis", "variant": "HAUPT", "signal_hash": "s1", "at_ms": 1797310000000,
         "trade": {"dir": -1, "entry_ms": 1797301000000, "exit_ms": 1797309000000, "net_r": 1.63, "legs": [["ZEIT", 1.0], ["ZEIT", 1.0]]}},
        {"kind": "ergebnis", "variant": "HAUPT", "signal_hash": "s0", "at_ms": 1797311000000, "trade": {"skip": "maker_sofort_ausfuehrbar"}},
        {"kind": "ergebnis", "variant": "V1_NAH", "signal_hash": "x1", "at_ms": 1797311000000, "trade": {"net_r": 9.0}},
        {"kind": "signal", "variant": "HAUPT", "hash": "s2", "at_ms": 1797375000000},
    ]
    return "\n".join(json.dumps(r) for r in rows) + "\nnot json\n"


def test_sniper_counts_only_the_main_variant_and_real_results() -> None:
    summary = journal_active.sniper_summary(_sniper_text(), seen=NOW - 60)
    assert [t["net_r"] for t in summary["trades"]] == [1.63]  # skips and other variants are not trades
    assert summary["pending"] == [1797375000.0] and summary["last_s"] == 1797375000.0
    html = journal_active.methods({"sniper": summary}, NOW)
    assert "+1.63 R" in html and "1 finished trade" in html and "1 order waiting or running" in html


def test_stale_and_missing_methods_say_so() -> None:
    lagebild = {"trades": [], "updated_at": "2026-12-15T10:00:00Z", "bilder": [{"lage": "SHORT"}]}
    html = journal_active.methods({"lagebild": lagebild}, NOW)
    assert "No new data since" in html and "TIM's trend picture right now: <b>SHORT</b>" in html
    assert html.count("No data on this computer") == 4  # both AI tracks, Sniper, coins


def test_ai_tracks_are_counted_apart_with_a_coin_flip_twin() -> None:
    old = {"_seen": NOW, "fragen": [{}, {}], "trades": [{"zeit_s": 1797300000, "beine": [
        {"gruppe": "KI", "richtung": "SHORT", "status": "ZU", "netto_r": 2.0, "grund": "ZIEL", "ende_s": 1797310000},
        {"gruppe": "ZUFALL", "richtung": "LONG", "status": "ZU", "netto_r": -1.0}]}]}
    new = {"_seen": NOW, "fragen": [{}], "trades": []}
    html = journal_active.methods({"gehirn": old, "gehirn_v2": new}, NOW)
    assert "AI judge · first cards" in html and "AI judge · new cards" in html
    assert "+2.00 R" in html and "coin-flip twin trading the same moments: -1.00 R" in html and "Asked at 1 zone so far" in html
    body = journal_active.page_body({"gehirn": old, "gehirn_v2": new}, "", NOW)
    assert "Latest finished trades" in body and "<td>AI judge · first cards</td>" in body


def test_coins_table_and_paper_entry() -> None:
    coins = {"BTW": {"ts": 1797356474.7, "price": 3.4412, "floor": 2.68, "ceil": 3.7, "lean": "down", "paper": None},
             "GOLD": {"ts": 1797350000.0, "price": 3730.5, "floor": 3704.0, "ceil": 3738.0, "lean": "flat", "paper": {"x": 1}}}
    body = journal_active.page_body({"coins": coins}, "", NOW)
    assert "Coins TIM is following" in body and "<b>BTW</b>" in body and "leans down" in body and "3,730.50" in body
    assert "1 paper short open" in body and "no entry" in body
    assert body.index("<b>BTW</b>") < body.index("<b>GOLD</b>")  # newest first


def test_broken_inputs_never_break_the_start_page() -> None:
    weird = {"lagebild": {"trades": 5}, "gehirn": {"trades": [1, {"beine": 2}]}, "gehirn_v2": {"fragen": 3},
             "sniper": {"trades": [{"dir": 1}]}, "coins": {"A": 1, "B": {"ts": "x", "price": True}}}
    page = public_en.journal_page({}, active=weird)
    assert "Methods running now" in page and "Paper journal" in page


def test_start_page_puts_old_rules_into_the_archive() -> None:
    page = public_en.journal_page({"mid": {"entries": []}, "tim": {"entries": []}}, None, active={})
    assert page.index("Methods running now") < page.index("Archive: older methods")
    assert "/journal?rule=tim" in page and "class='pj-tab pj-tab--active'" not in page
    detail = public_en.journal_page({"mid": {"entries": []}}, "tim", active={})
    assert "<b>Archive.</b>" in detail and "Methods running now" not in detail


def test_loaders(tmp_path) -> None:
    (tmp_path / "s.jsonl").write_text(_sniper_text())
    (tmp_path / "c.json").write_text(json.dumps({"BTW": {"ts": 1.0}}))
    assert journal_active.load_sniper(tmp_path / "s.jsonl")["trades"][0]["net_r"] == 1.63
    assert journal_active.load_json(tmp_path / "c.json")["_seen"] > 0
    assert journal_active.load_sniper(tmp_path / "none") is None and journal_active.load_json(tmp_path / "none") is None
