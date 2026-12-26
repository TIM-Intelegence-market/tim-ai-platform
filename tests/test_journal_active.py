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
    assert "AI brain · first cards" in html and "AI brain · new cards" in html
    assert "+2.00 R" in html and "coin-flip twin trading the same moments: -1.00 R" in html and "Asked at 1 zone so far" in html
    body = journal_active.method_body("ai-first", {"gehirn": old, "gehirn_v2": new}, NOW)
    assert "All finished trades (1)" in body and "<td>AI brain · first cards</td>" in body
    assert "All finished trades (0)" in journal_active.method_body("ai-new", {"gehirn": old, "gehirn_v2": new}, NOW)


def test_coins_table_and_paper_entry() -> None:
    coins = {"BTW": {"ts": 1797356474.7, "price": 3.4412, "floor": 2.68, "ceil": 3.7, "lean": "down", "paper": None},
             "GOLD": {"ts": 1797350000.0, "price": 3730.5, "floor": 3704.0, "ceil": 3738.0, "lean": "flat", "paper": {"x": 1}}}
    body = journal_active.method_body("coins", {"coins": coins}, NOW)
    assert "Coins TIM is following" in body and "<b>BTW</b>" in body and "leans down" in body and "3,730.50" in body
    assert "1 paper short open" in body and "no entry" in body
    assert body.index("<b>BTW</b>") < body.index("<b>GOLD</b>")  # newest first


def test_broken_inputs_never_break_the_start_page() -> None:
    weird = {"lagebild": {"trades": 5}, "gehirn": {"trades": [1, {"beine": 2}]}, "gehirn_v2": {"fragen": 3},
             "sniper": {"trades": [{"dir": 1}]}, "coins": {"A": 1, "B": {"ts": "x", "price": True}}}
    page = public_en.journal_page({}, active=weird)
    assert "Strategies running now" in page and "Paper journal" in page


def test_start_page_puts_old_rules_into_the_archive() -> None:
    page = public_en.journal_page({"mid": {"entries": []}, "tim": {"entries": []}}, None, active={})
    assert page.index("Strategies running now") < page.index("<h2>Earlier strategies</h2>")
    assert "/journal?rule=tim" in page and "class='pj-tab pj-tab--active'" not in page
    detail = public_en.journal_page({"mid": {"entries": []}}, "tim", active={})
    assert "<b>Archive.</b>" in detail and "Strategies running now" not in detail


def test_loaders(tmp_path) -> None:
    (tmp_path / "s.jsonl").write_text(_sniper_text())
    (tmp_path / "c.json").write_text(json.dumps({"BTW": {"ts": 1.0}}))
    assert journal_active.load_sniper(tmp_path / "s.jsonl")["trades"][0]["net_r"] == 1.63
    assert journal_active.load_json(tmp_path / "c.json")["_seen"] > 0
    assert journal_active.load_sniper(tmp_path / "none") is None and journal_active.load_json(tmp_path / "none") is None


def test_running_tests_show_progress_and_no_numbers_before_the_target() -> None:
    shadows = [
        {"key": "lsob", "status": "SAMMELT", "n": 3, "target": 30, "numbers": {"summe_r": 9.9}},
        {"key": "stop_15m", "status": "URTEIL_DA", "n": 40, "target": 40,
         "numbers": {"STOP_ENG": {"ergebnis": "SCHLECHTER"}, "STOP_WEIT": {"ergebnis": "GLEICH"}}},
        {"key": "setups", "status": "FEHLER", "fehler": "ValueError"},
    ]
    html = journal_active._running_tests({"shadows": shadows, "sniper": {"trades": [{"net_r": 1.0}] * 44}})
    assert "44 / 150" in html and "3 / 30" in html and "<progress" in html and "style=" not in html  # CSP: no inline style
    assert "9.9" not in html and "9,9" not in html  # referee rule: no result before the target
    assert "tighter stop worse, wider stop no difference" in html and "File unreadable" in html and "24 Jan 2027" in html


def test_backtests_grouped_one_line_each() -> None:
    book = [{"id": "S1", "status": "confirmed", "verdict_en": "CPI swings confirmed.", "started": "2026-10-13"},
            {"id": "S55", "status": "failed", "verdict_en": "Night setups lost.", "started": "2026-12-11"},
            {"id": "S10", "status": "not_testable", "title": "IB", "started": "x"},
            {"id": "S41", "status": "running", "verdict_en": "Call wall watched."}]
    html = journal_active._backtests(book)
    assert "All backtests done (3)" in html and "1 failed" in html and "Night setups lost." in html and "Dec 2026" in html
    assert "Call wall" not in html  # running studies are not backtests
    assert journal_active._backtests(None) == "" and journal_active._backtests([]) == ""


def test_real_logbook_has_an_english_line_for_every_entry() -> None:
    book = journal_active.load_logbook(journal_active.REPO / journal_active.LOGBOOK)
    assert book and all(e.get("verdict_en") for e in book)
    assert len({e["id"] for e in book}) == len(book)
    html = journal_active._backtests(book)
    assert "S7b" in html and "S55" in html



def test_every_strategy_has_its_own_journal_linked_from_its_card() -> None:
    lagebild = {"trades": [{"id": "t1", "richtung": "SHORT", "status": "GESCHLOSSEN", "eroeffnet": "2026-12-14T16:47:15Z",
                            "fest": {"netto_r": 2.15, "geschlossen": "2026-12-15T04:08:00Z"},
                            "laeufer": {"netto_r": 4.3, "grund": "ZEIT", "geschlossen": "2026-12-17T16:47:00Z"}}]}
    sniper = journal_active.sniper_summary(_sniper_text(), seen=NOW - 60)
    active = {"lagebild": lagebild, "sniper": sniper}
    start = public_en.journal_page({}, None, active=active)
    for key in journal_active.METHOD_KEYS:
        assert f"href='/journal?rule={key}'" in start
    assert "Open journal →" in start and "All finished trades" not in start  # no mixed table on the start page
    trend = public_en.journal_page({}, "trend", active=active)
    assert "Journal · Market picture" in trend and "All finished trades (1)" in trend and "+4.30 R" in trend
    assert "aria-current='page'" in trend and "← All strategies" in trend and "Sniper</td>" not in trend
    snip = public_en.journal_page({}, "sniper", active=active)
    assert "All finished trades (1)" in snip and "+1.63 R" in snip and "Market picture</td>" not in snip


def test_strategy_journal_survives_broken_data() -> None:
    for key in journal_active.METHOD_KEYS:
        page = public_en.journal_page({}, key, active={"lagebild": {"trades": 5}, "gehirn": {"trades": [1, {"beine": 2}]},
                                                      "sniper": {"trades": [{"dir": 1}]}, "coins": {"A": 1}})
        assert "Journal ·" in page


def test_one_broken_sniper_trade_does_not_empty_the_table() -> None:
    sniper = {"trades": [{"dir": 1, "entry_ms": 1797301000000, "exit_ms": 1797309000000, "net_r": 1.5},
                         {"dir": -1, "exit_ms": "kaputt", "net_r": -1.0},
                         {"dir": 1, "exit_ms": True, "entry_ms": True, "net_r": 0.5},
                         {"dir": 1, "exit_ms": 10 ** 30, "entry_ms": -(10 ** 30), "net_r": 0.25, "reason": chr(0xD800)}]}
    body = journal_active.method_body("sniper", {"sniper": sniper}, NOW)
    assert "+1.50 R" in body and "-1.00 R" in body and "+0.25 R" in body
    body.encode("utf-8")  # a broken character in the file must not break the page


def test_huge_sniper_result_skips_only_that_trade() -> None:
    rows = [{"kind": "ergebnis", "variant": "HAUPT", "trade": {"net_r": 10 ** 400}},
            {"kind": "ergebnis", "variant": "HAUPT", "trade": {"net_r": 1.0}}]
    summary = journal_active.sniper_summary("\n".join(json.dumps(r) for r in rows), seen=NOW)
    assert [t["net_r"] for t in summary["trades"]] == [1.0]


def test_deeply_nested_sniper_line_is_skipped() -> None:
    text = "[" * 100000 + "\n" + _sniper_text()
    summary = journal_active.sniper_summary(text, seen=NOW)
    assert [t["net_r"] for t in summary["trades"]] == [1.63]


def test_ai_table_counts_what_the_card_counts() -> None:
    gehirn = {"_seen": NOW, "trades": [
        {"zeit_s": 1797300000, "beine": [{"gruppe": "KI", "richtung": "SHORT", "status": "ZU", "netto_r": 2.0, "ende_s": 1797310000}]},
        {"zeit_s": 1797301000, "beine": [{"gruppe": "KI", "richtung": "LONG", "status": "OFFEN", "netto_r": None}]},
        {"zeit_s": 1797302000, "beine": [{"gruppe": "KI", "richtung": "LONG", "status": "ZU", "netto_r": "x"}]},
        {"zeit_s": 1797303000, "beine": [{"gruppe": "KI", "richtung": "LONG", "status": "ZU", "netto_r": True}]}]}
    body = journal_active.method_body("ai-first", {"gehirn": gehirn}, NOW)
    assert "All finished trades (1)" in body and "1 finished trade" in body


def test_broken_file_only_hides_its_own_strategy(tmp_path, monkeypatch) -> None:
    from src.dashboard import public_server

    def boom(path):
        raise RecursionError("too deep")

    monkeypatch.setattr(journal_active, "load_sniper", boom)
    monkeypatch.setattr("src.dashboard.state.active_method_paths",
                        lambda: {"gehirn_v2": None, "sniper": tmp_path / "s.jsonl", "coins": None})
    holder = type("H", (), {"journal_paths": lambda self: {}})()
    found = public_server.PublicDashboardServer.active_methods(holder)
    assert found["sniper"] is None and "logbook" in found


def test_absurd_times_and_results_never_hide_valid_trades() -> None:
    rows = [{"kind": "signal", "variant": "HAUPT", "hash": "z", "at_ms": 10 ** 400},
            {"kind": "ergebnis", "variant": "HAUPT", "at_ms": 10 ** 30, "trade": {"net_r": 2.0, "exit_ms": 10 ** 30, "entry_ms": -(10 ** 30)}},
            {"kind": "ergebnis", "variant": "HAUPT", "trade": {"net_r": 1.0, "exit_ms": 1797309000000}}]
    summary = journal_active.sniper_summary("\n".join(json.dumps(r) for r in rows), seen=NOW)
    body = journal_active.method_body("sniper", {"sniper": summary}, NOW)
    assert "2 finished trades" in body and "All finished trades (2)" in body
    gehirn = {"_seen": NOW, "trades": [{"zeit_s": 1797300000 + i, "beine": [{"gruppe": "KI", "status": "ZU", "netto_r": 1e308}]}
                                       for i in range(2)]}
    assert "All finished trades (0)" in journal_active.method_body("ai-first", {"gehirn": gehirn}, NOW)


def test_start_page_is_sorted_and_uses_the_chart_names() -> None:
    page = public_en.journal_page({"mid": {"entries": []}}, None, active={"logbook": [{"id": "S1", "status": "failed"}], "shadows": []})
    order = [page.index(f"id='{anchor}'") for anchor in ("running", "earlier", "tests", "backtests")]
    assert order == sorted(order) and all(f"href='#{a}'" in page for a in ("running", "earlier", "tests", "backtests"))
    assert "Market picture" in page and "AI brain · first cards" in page and "Trend trade" not in page and "AI judge" not in page


def test_contents_link_only_parts_that_are_on_the_page() -> None:
    page = public_en.journal_page({}, None, active={"gehirn": {"trades": 42}, "logbook": 7, "shadows": 3})
    for anchor in ("earlier", "tests", "backtests"):
        assert (f"href='#{anchor}'" in page) == (f"id='{anchor}'" in page)
    assert "href='#running'" in page and "id='running'" in page


def _setup_trades(setup: str, values: list[float]) -> list[dict]:
    return [{"setup": setup, "net_r": v, "exit_ms": 1797000000000 + i * 60000} for i, v in enumerate(values)]


def test_sniper_abort_rule_is_computed_per_setup_at_74_75_and_76() -> None:
    """Review 26.12.2026: the rule stood on the page as a sentence. Now a program checks it, per setup as the plan says."""
    losing = [-2.0, -1.0, 0.5] * 26  # mean -0.83 R
    assert journal_active.sniper_rule(_setup_trades("A", losing[:74]))[0]["stopped_at"] is None
    assert journal_active.sniper_rule(_setup_trades("A", losing[:75]))[0]["stopped_at"] == 75
    assert journal_active.sniper_rule(_setup_trades("A", losing[:76]))[0]["stopped_at"] == 75  # the first moment stays
    mild = [-1.0, 0.7] * 40  # mean -0.15 R: above the limit, no stop
    assert journal_active.sniper_rule(_setup_trades("A", mild))[0]["stopped_at"] is None
    wide = [-12.0, 11.0] * 40  # mean -0.5 R, but the 95 % bound is above zero: the plan does not stop it
    assert journal_active.sniper_rule(_setup_trades("A", wide))[0]["stopped_at"] is None
    late = [0.5] * 75 + [-3.0] * 40  # met only later: the stop moment is where it first held
    assert journal_active.sniper_rule(_setup_trades("A", late))[0]["stopped_at"] > 75
    # 81 losing trades spread over four setups: no setup has 75 of its own, so the rule has not been checked yet
    spread = [t for name in "ABC" for t in _setup_trades(name, losing[:20])] + _setup_trades("BASE", losing[:21])
    rule = journal_active.sniper_rule(spread)
    assert [r["n"] for r in rule] == [20, 20, 21, 20] and not any(r["stopped_at"] for r in rule)
    assert journal_active.sniper_rule([{"dir": 1}, 5, None]) == [] and journal_active.sniper_rule(None) == []


def test_sniper_card_and_test_row_show_the_rule_state() -> None:
    losing = [-2.0, -1.0, 0.5] * 26
    stopped = {"trades": _setup_trades("A", losing) + _setup_trades("B", [1.0]), "pending": [], "last_s": NOW - 50, "_seen": NOW - 10}
    card = journal_active.methods({"sniper": stopped}, NOW)
    assert "Stopped by its own rule in 1 of 2 setups" in card and "Setup A: 78 trades" in card and "stopped by its rule at 75 trades" in card
    assert "Setup B: 1 trade, +1.00 R each, rule checks from 75" in card and "Waiting for price" not in card
    page = public_en.journal_page({}, active={"sniper": stopped, "paused": NOW - 3600})
    assert "Stopped by its own rule" in page and ">Collecting<" not in page  # the rule wins over the pause
    open_one = {"trades": _setup_trades("A", [1.0]), "pending": [], "last_s": NOW - 50, "_seen": NOW - 10}
    page = public_en.journal_page({}, active={"sniper": open_one})
    assert ">Collecting<" in page and "after 75 of its own trades" in page and "Check planned for" in page
    assert "Checked on" not in page  # a date in the future is a plan, not a finished check


def test_a_pause_is_shown_as_a_pause_everywhere() -> None:
    """Review 26.12.2026: four of five strategies stood under "running now" although paper trading rests since 22.12."""
    lagebild = {"trades": [{"status": "OFFEN"}], "updated_at": "2026-12-15T10:00:00Z", "bilder": [{"lage": "SHORT"}]}
    gehirn = {"trades": [], "fragen": [], "_seen": NOW - 10}
    coins = {"BTW": {"ts": NOW - 100, "price": 1.0, "paper": True}}
    active = {"lagebild": lagebild, "gehirn": gehirn, "gehirn_v2": gehirn, "coins": coins,
              "sniper": {"trades": [], "pending": [NOW - 60], "_seen": NOW - 10}, "paused": NOW - 86400}
    page = public_en.journal_page({}, active=active)
    assert "Strategies paused" in page and "Strategies running now" not in page and "Paper trading is paused." in page
    assert "Trades left open at the pause" in page and "Open trades and the AI's latest view" not in page
    assert page.count("Paused since") >= 7  # banner, five cards, test rows
    assert "1 trade left open, outcome not tracked" in page
    for wrong in ("Watching, no trade open", "Watching, mostly waits", "paper short open</span>", "order waiting or running",
                  ">Collecting<", "TIM's trend picture right now"):
        assert wrong not in page, wrong
    assert "Live and shadow tests paused" in page and "Check planned for" not in page
    assert "Paused since" in journal_active.method_body("trend", active, NOW)
    running = public_en.journal_page({}, active={**active, "paused": None})
    assert "Strategies running now" in running and "Paused since" not in running and "Open trades and the AI's latest view" in running
    assert "so a stopped trade ends below −1 R" in running
