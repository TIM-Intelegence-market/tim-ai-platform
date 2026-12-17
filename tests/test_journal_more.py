from __future__ import annotations

import json

from src.dashboard import journal_more, public_en


def _files(tmp_path):
    snipe = tmp_path / "snipe_log.jsonl"
    snipe.write_text("\n".join(json.dumps(r) for r in [
        {"kind": "card"}, {"kind": "skip", "id": "skip-1"},
        {"kind": "decision", "id": "snipe-1", "action": "SHORT", "candle_epoch": 1797272100.0},
        {"kind": "result", "decision_id": "snipe-1", "action": "SHORT", "outcome": "Zeitstopp", "r": -0.822}]) + "\nkaputt\n")
    zones = tmp_path / "tim_zonen_urteil.json"
    zones.write_text(json.dumps({"trades": [
        {"status": "GESCHLOSSEN", "richtung": "SHORT", "eroeffnet": "2026-12-08T12:31:00Z", "netto_r": 2.086, "grund": "ZIEL_2"},
        {"status": "GESCHLOSSEN", "richtung": "LONG", "eroeffnet": "2026-12-07T23:32:00Z", "netto_r": True},
        {"status": "BEOBACHTET"}, {"status": "BEOBACHTET"}, {"status": "UEBERSPRUNGEN"}, 7]}))
    shorts = tmp_path / "shorts"
    (shorts / "zonen").mkdir(parents=True)
    (shorts / "zonen" / "river_trades.json").write_text(json.dumps({"trades": [
        {"zeit": "2026-12-16T13:40:00+00:00", "status": "STOP", "r": -1.05}, {"status": "OFFEN", "r": -0.05},
        {"zeit": "2026-12-15T13:40:00+00:00", "status": "ZIEL", "r": 10 ** 400}]}))
    (shorts / "zonen" / "broken_trades.json").write_text("{nope")
    (shorts / "shorts.json").write_text(json.dumps({"trades": [
        {"t": "2026-12-16T14:47:02+00:00", "coin": "PIEVERSE", "pair": "PIEVERSEUSDT", "who": "Geheimer Name", "text": "geheimer text", "status": "STOP", "r": -1.01},
        {"t": "2026-12-16T15:00:00+00:00", "coin": "ABC", "who": "Geheimer Name", "status": "OFFEN"}]}))
    return {"snipe1": snipe, "zones": zones, "coin-shorts": shorts / "zonen", "group-calls": shorts}


def test_each_system_is_read_into_the_same_shape(tmp_path) -> None:
    more = journal_more.load_all(_files(tmp_path), owner=True)
    assert [r["r"] for r in more["snipe1"]["rows"]] == [-0.822] and more["snipe1"]["rows"][0]["side"] == "SHORT"
    assert [r["r"] for r in more["zones"]["rows"]] == [2.086] and "2 zone visits only watched" in more["zones"]["note"]
    assert [r["r"] for r in more["coin-shorts"]["rows"]] == [-1.05] and more["coin-shorts"]["open"] == 1
    assert more["coin-shorts"]["rows"][0]["what"] == "RIVER"
    assert [r["what"] for r in more["group-calls"]["rows"]] == ["PIEVERSE"] and more["group-calls"]["open"] == 1


def test_group_calls_are_owner_only_and_never_show_names(tmp_path) -> None:
    paths = _files(tmp_path)
    member = {"more": journal_more.load_all(paths, owner=False), "owner": False}
    owner = {"more": journal_more.load_all(paths, owner=True), "owner": True}
    assert "group-calls" not in member["more"]
    start_member, start_owner = public_en.journal_page({}, None, active=member), public_en.journal_page({}, None, active=owner)
    assert "Group calls" not in start_member and "rule=group-calls" not in start_member
    assert "Group calls" in start_owner and "rule=group-calls" in start_owner
    assert "Journal · Group calls" not in public_en.journal_page({}, "group-calls", active=member)  # falls back to the start page
    page = public_en.journal_page({}, "group-calls", active=owner)
    assert "Journal · Group calls" in page and "PIEVERSE" in page and "Geheimer" not in page and "geheimer text" not in page


def test_start_page_and_own_journal(tmp_path) -> None:
    active = {"more": journal_more.load_all(_files(tmp_path), owner=False), "owner": False}
    start = public_en.journal_page({"mid": {"entries": []}}, None, active=active)
    assert start.index("id='running'") < start.index("id='more'") < start.index("id='earlier'") and "href='#more'" in start
    for key in ("snipe1", "zones", "coin-shorts"):
        assert f"/journal?rule={key}" in start
    page = public_en.journal_page({}, "zones", active=active)
    assert "Journal · Zone verdict" in page and "All finished trades (1)" in page and "+2.09 R" in page and "target 2 reached" in page
    assert "All finished trades (1)" in public_en.journal_page({}, "snipe1", active=active)


def test_missing_and_broken_sources_hide_only_themselves(tmp_path) -> None:
    more = journal_more.load_all({"snipe1": tmp_path / "x", "zones": None, "coin-shorts": tmp_path, "group-calls": 5}, owner=True)
    assert all(more[k] is None for k in journal_more.KEYS)
    active = {"more": more, "owner": True}
    assert "No data on this computer" in public_en.journal_page({}, None, active=active)
    assert "No finished trade yet" in public_en.journal_page({}, "zones", active=active)
    assert "id='more'" in public_en.journal_page({}, None, active={"more": 5})
    assert "Strategies running now" in public_en.journal_page({}, "zones", active={"more": 5})
    assert "No data on this computer" in public_en.journal_page({}, "zones", active={"more": {"zones": 5}})


def test_only_short_plain_labels_and_odd_dates_keep_the_trade(tmp_path) -> None:
    shorts = tmp_path / "shorts"
    shorts.mkdir()
    (shorts / "shorts.json").write_text(json.dumps({"trades": [
        {"t": "9999-12-31T23:59:59+00:00", "coin": {"who": "Geheimer Name"}, "status": "ein langer geheimer text aus der gruppe", "r": 1.0},
        {"t": "2026-12-16T14:47:02+00:00", "coin": "Vorname", "pair": "ABCUSDT", "status": "Nachname", "r": 0.5}]}))
    active = {"more": journal_more.load_all({"group-calls": shorts}, owner=True), "owner": True}
    page = public_en.journal_page({}, "group-calls", active=active)
    assert "All finished trades (2)" in page and "2 finished trades" in page and "+1.00 R" in page
    assert "Geheimer" not in page and "geheimer text" not in page and "Vorname" not in page and "Nachname" not in page


def test_snipe_exit_reasons_with_spaces_are_kept(tmp_path) -> None:
    log = tmp_path / "s.jsonl"
    log.write_text("\n".join(json.dumps({"kind": "result", "action": "LONG", "outcome": o, "r": 1.0})
                             for o in ("Stop nach Ziel 1", "Ziel 2", "Zeitstopp", "weggelaufen")))
    assert [r["why"] for r in journal_more.load_snipe1(log)["rows"]] == ["stopped after target 1", "target 2 reached", "time limit reached"]
