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
    assert "No new data since" in html and "own trend picture (daily and 4-hour) right now: <b>SHORT</b>. It is not TIM's stand for the market" in html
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


def _sniper(**extra) -> dict:
    trades = [{"setup": "A", "net_r": -1.0}] * 10 + [{"setup": "BASE", "net_r": -1.0}] * 70
    return {"trades": trades, "stopped": [], "pending": [], "last_s": NOW, "_seen": NOW, **extra}


def test_sniper_control_group_is_not_counted_as_sniper() -> None:
    card = journal_active.methods({"sniper": _sniper()}, NOW)
    assert "10 finished trades" in card and "70 trades of the control group" in card
    rows = journal_active._running_tests({"sniper": _sniper()}, NOW)
    assert "setup A" in rows and "10 / 150" in rows and "80 / 150" not in rows


def test_sniper_status_comes_from_the_loss_rule_and_the_age_of_the_data() -> None:
    def rows(**extra) -> str:
        return journal_active._running_tests({"sniper": _sniper(**extra)}, NOW).split("News pause")[0]

    assert "Collecting" in rows() and "Stopped: lost too much" not in rows()
    assert "Stopped: lost too much" in rows(stopped=["A"])
    assert "Stopped: lost too much" in rows(trades=[{"setup": "A", "net_r": r} for r in [-1.0, -0.5] * 38])
    old = rows(_seen=NOW - 4 * 86400)
    assert "No new data since" in old and "Collecting" not in old
    line = json.dumps({"kind": "abbruch", "variant": "HAUPT", "setup": "A", "at_ms": 1797311000000})
    assert journal_active.sniper_summary(line)["stopped"] == ["A"]


def test_pause_is_visible_everywhere_and_nothing_looks_running(tmp_path, monkeypatch) -> None:
    from src.dashboard import paper_pause, public_en

    trade = {"id": "x", "status": "OFFEN", "richtung": "SHORT", "eroeffnet": "2026-12-22T09:00:00Z"}
    active = {"lagebild": {"trades": [trade], "updated_at": "2026-12-22T11:00:00Z", "bilder": [{"lage": "SHORT"}]},
              "sniper": _sniper(), "shadows": [{"key": "lsob", "status": "SAMMELT", "n": 3, "target": 30}]}
    running = public_en.journal_page({}, active=active)
    assert "Paused since" not in running and "Strategies running now" in running
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", tmp_path / "PAPIER_AUS")
    paper_pause.PAUSE_FILE.write_text("")
    page = public_en.journal_page({}, active=active)
    assert "<b>Paused since" in page and "running now</h2>" not in page and "Strategies running now" not in page
    assert "paused, not followed since" in page and "The idea still holds" not in page
    assert "Collecting" not in journal_active._running_tests({"shadows": active["shadows"]}, NOW)
    for rule in ("trend", "sniper", "mid"):
        assert "<b>Paused since" in public_en.journal_page({}, rule, active=active), rule


def test_an_old_shadow_file_is_not_called_unreadable(tmp_path, monkeypatch) -> None:
    from src.dashboard import paper_pause

    old, broken = ({"key": k, "status": "FEHLER", "fehlerart": a} for k, a in (("lsob", "veraltet"), ("pullback", "defekt")))
    html = journal_active._running_tests({"shadows": [old, broken]}, NOW)
    assert "No new data" in html and html.count("File unreadable") == 1 and "Will be checked on" in html
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", tmp_path / "PAPIER_AUS")
    paper_pause.PAUSE_FILE.write_text("")
    html = journal_active._running_tests({"shadows": [old, broken]}, NOW)
    assert "Paused since" in html and "No new data" not in html and html.count("File unreadable") == 1


def test_open_tabs_do_not_grow_old() -> None:
    from src.dashboard import public_en

    reload = "<meta http-equiv='refresh' content='300'>"
    assert reload in public_en.journal_page({}, active={})
    chart = public_en.chart_page("BTCUSDT", "1h", "<section class='tc-summary'>x</section>")
    assert reload not in public_en.name_page()
    assert reload not in chart and "id='tc-text' data-fresh" in chart and "id='tc-text-age'" in chart


def test_the_ai_card_is_paused_too(tmp_path, monkeypatch) -> None:
    from src.dashboard import paper_pause

    state = {"trades": [{"status": "OFFEN", "richtung": "LONG"}], "fragen": [], "_seen": NOW}
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", tmp_path / "PAPIER_AUS")
    assert "Paused" not in journal_active._gehirn_card(state, NOW, "x", "y")
    paper_pause.PAUSE_FILE.write_text("")
    html = journal_active._gehirn_card(state, NOW, "x", "y")
    assert "Paused since" in html and " open" not in html


def test_sniper_card_and_table_know_the_loss_rule_and_every_setup() -> None:
    line = {"kind": "signal", "variant": "HAUPT", "at_ms": 1797375000000}
    text = "\n".join(json.dumps({**line, "hash": s, "setup": s}) for s in ("A", "BASE"))
    assert len(journal_active.sniper_summary(text, NOW)["pending"]) == 1  # the control group is no Sniper order
    assert "Stopped by the loss rule: setup A." in journal_active._sniper_card(_sniper(stopped=["A"]), NOW)
    assert "Stopped: lost too much" in journal_active._sniper_card(_sniper(stopped=["A", "B", "C"]), NOW)
    rows = journal_active._running_tests({"sniper": _sniper()}, NOW)
    assert all(f"setup {s}" in rows for s in "ABC") and rows.count("0 / 150</span>") == 3  # 10, 0 and 0


def test_pause_reaches_open_trades_rule_journals_and_ai_tests(tmp_path, monkeypatch) -> None:
    from src.dashboard import paper_pause

    legs = {"status": "OFFEN", "stop_aktiv": 45963.05}
    trade = {"id": "x", "status": "OFFEN", "richtung": "SHORT", "eroeffnet": "2026-12-22T05:23:44Z", "fest": legs,
             "laeufer": {**legs, "ziel_1": "2026-12-22T06:00:00Z"}}
    brain = {"trades": [], "fragen": [], "_seen": NOW}
    active = {"lagebild": {"trades": [trade], "bilder": [{"lage": "SHORT"}]}, "gehirn": brain, "gehirn_v2": brain,
              "coins": {"X": {"paper": True, "ts": NOW}}}
    plan = {"id": "abcdef123456", "status": "FILLED", "direction": "LONG", "entry": 1.0, "stop": 0.9, "targets": [2.0], "created_at": "2026-12-22T05:00:00Z"}
    rules = {"mid": {"entries": [plan]}}
    monkeypatch.setattr(paper_pause, "PAUSE_FILE", tmp_path / "PAPIER_AUS")
    assert "still running" in public_en.journal_page({}, active=active) and "Paused" not in public_en.trade_page(rules, "mid", "abcdef123456")
    paper_pause.PAUSE_FILE.write_text("")
    page = public_en.journal_page({}, active=active)
    assert "still running" not in page and ": running" not in page and "trend picture unknown" not in page and "right now: <b>" not in page
    assert "Not settled yet" in page and "No verdict during the pause" in page
    assert "Collecting" not in journal_active._running_tests({"gehirn": brain}, NOW)
    assert "1 paper short open" in page and "coin follow-up go on" in page  # the coin follow-up is not part of the pause
    for html in (public_en.trade_page(rules, "mid", "abcdef123456"), public_en.journal_page(rules, "mid", active=active)):
        assert "<b>Paused since" in html and "not settled yet" in html
