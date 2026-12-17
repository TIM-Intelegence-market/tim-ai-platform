"""Tägliche Lernschleife (Uzi 11.12.2026 "go schleife"): Schiedsrichter-Regeln und Morgenbericht."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.dashboard import exit_shadow, stop_shadow
from src.research_lab.workshop import lernschleife as ls
from src.research_lab.workshop.schedule import Workshop

NOW = datetime(2026, 12, 12, 7, 0, tzinfo=timezone.utc)


def _stop_summary(complete: int, verdicts: dict | None = None) -> dict:
    return {"complete": complete, "target": 40, "verdicts": verdicts or {}, "ended": False}


def test_no_numbers_before_target(monkeypatch) -> None:
    monkeypatch.setattr(exit_shadow, "summary", lambda s: {"trades": 5, "target": 30,
                                                            "LAEUFER": {"vs_fest": 1.3, "closed": 5}})
    fam = ls._exit({"runs": {}})[0]
    assert fam["status"] == "SAMMELT" and fam["numbers"] is None and fam["vorschlag"] is None
    assert "+1,3" not in ls.render(ls.build([fam], [], NOW))


def test_numbers_at_target_but_no_proposal_without_frozen_verdict(monkeypatch) -> None:
    monkeypatch.setattr(exit_shadow, "summary", lambda s: {"trades": 30, "target": 30,
                                                            "LAEUFER": {"vs_fest": 4.4, "closed": 30}})
    fam = ls._exit({"runs": {}})[0]
    report = ls.build([fam], [], NOW)
    assert fam["status"] == "URTEIL_FAELLIG" and fam["numbers"]["LAEUFER"]["gegen_grundregel_r"] == 4.4
    assert report["vorschlaege"] == [] and "Kein Vorschlag" in ls.render(report)


def test_proposal_only_from_frozen_better_verdict(monkeypatch) -> None:
    got = {"trades": 40, "STOP_ENG": {"mean_diff_r": 0.12, "result": "BESSER"},
           "STOP_WEIT": {"mean_diff_r": -0.1, "result": "NICHT_BELEGT"}}
    monkeypatch.setattr(stop_shadow, "summary", lambda s: _stop_summary(40, {"40": got}))
    monkeypatch.setattr(stop_shadow, "sample", lambda s, n: [{}] * n)
    fam = ls._stop({"x": 1})[0]
    assert fam["status"] == "URTEIL_DA" and "STOP_ENG" in fam["vorschlag"] and "STOP_WEIT" not in fam["vorschlag"]
    title, _ = ls.push_text(ls.build([fam], [], NOW))
    assert title == "TIM lernt: Vorschlag"
    got["STOP_ENG"]["result"] = "NICHT_BELEGT"
    assert ls._stop({"x": 1})[0]["vorschlag"] is None


def test_stop_complete_without_verdict_still_collects(monkeypatch) -> None:
    monkeypatch.setattr(stop_shadow, "summary", lambda s: _stop_summary(41))
    fam = ls.build(ls._stop({"x": 1}), [{"tag": "2026-12-05", "n": {"stop_15m": 30}}], NOW)["varianten"][0]
    assert fam["status"] == "SAMMELT" and fam["wochen_bis_urteil"] is None  # never a negative estimate


def test_new_since_yesterday_and_pace() -> None:
    fam = ls._family("pullback", "Neue Regel", "Rücksetzer", 10, 30)
    history = [{"tag": "2026-12-05", "n": {"pullback": 3}}, {"tag": "2026-12-11", "n": {"pullback": 8}},
               {"tag": "2026-12-12", "n": {"pullback": 99}}]  # same day: ignored
    row = ls.build([fam], history, NOW)["varianten"][0]
    assert row["neu"] == 2 and row["wochen_bis_urteil"] == round(20 / 1.0 / 7, 1)
    first = ls.build([fam], [], NOW)["varianten"][0]
    assert first["neu"] is None and first["wochen_bis_urteil"] is None


def test_broken_file_is_a_visible_line_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / "data/journal").mkdir(parents=True)
    (tmp_path / stop_shadow.DEFAULT_PATH).write_text("{kaputt", encoding="utf-8")
    rows = [r for r in ls.collect(tmp_path, NOW) if r["key"] == "stop_15m"]
    assert len(rows) == 1 and rows[0]["status"] == "FEHLER" and "JSONDecodeError" in rows[0]["fehler"]
    assert "nicht gelesen" in ls.render(ls.build(rows, [], NOW))


def test_history_skips_bad_lines(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    path.write_text('{"tag": "2026-12-11", "n": {"a": 1}}\nkaputt\n[1]\n', encoding="utf-8")
    assert ls.read_history(path) == [{"tag": "2026-12-11", "n": {"a": 1}}]


def test_daily_task_writes_report_history_and_pushes(tmp_path: Path) -> None:
    sent = []
    workshop = Workshop(tmp_path, ps=lambda: "", push=lambda title, text: sent.append((title, text)))
    first = workshop.run_daily(NOW)
    assert first["push"] == "ok" and sent and sent[0][0] == "TIM lernt: Datenausfall"  # leerer Ordner = keine Daten
    folder = tmp_path / "data/research/reports"
    text = (folder / "tag_2026-12-12.md").read_text(encoding="utf-8")
    assert text.startswith("# TIM lernt: Morgenbericht") and "Datenausfall" in text and "sammeln noch" not in text
    assert json.loads((folder / "tag_2026-12-12.json").read_text(encoding="utf-8"))["aendert_tim"] is False
    assert len(ls.read_history(folder / ls.HISTORY)) == 1

    def broken(title: str, text: str) -> None:
        raise OSError("kein Netz")
    workshop.push = broken
    assert workshop.run_daily(NOW)["push"].startswith("Fehler")


def test_setup_between_30_and_40_shows_no_numbers() -> None:
    group = {"n": 35, "summe_r": 3.5, "mittel_r": 0.1, "gewinner": 20}
    fams = ls._setups({"urteil_ab": 40, "beendet": [], "FAV": {"mit_gegenspieler": group}, "AAR": {}})
    fav = fams[0]
    assert fav["status"] == "SAMMELT" and fav["target"] == 40 and fav["numbers"] is None
    text = ls.render(ls.build(fams, [], NOW))
    assert "3,5" not in text and "+0,10" not in text


def test_numbers_never_rendered_while_collecting() -> None:
    fam = ls._family("x", "Einstieg", "Test", 5, 30)
    fam["numbers"] = {"summe_r": 9.99, "mittel_r": 2.0}
    assert "9,99" not in ls.render(ls.build([fam], [], NOW))


def test_report_never_moves_or_rewrites_shadow_files(tmp_path: Path) -> None:
    from src.dashboard import (
        exit_shadow,
        pullback_schatten,
        setup_schatten,
        zonen_frueh,
    )
    (tmp_path / "data/journal").mkdir(parents=True)
    paths = [tmp_path / m.DEFAULT_PATH for m in (exit_shadow, stop_shadow, zonen_frueh, pullback_schatten, setup_schatten)]
    for path in paths:
        path.write_text('{"schema": "falsch"}', encoding="utf-8")
    rows = ls.collect(tmp_path, NOW)
    assert {r["status"] for r in rows} == {"FEHLER"} and len(rows) == 7  # 5 kaputt + 2 fehlend, keine still
    assert all(p.read_text(encoding="utf-8") == '{"schema": "falsch"}' for p in paths)
    assert sorted(x.name for x in (tmp_path / "data/journal").iterdir()) == sorted(p.name for p in paths)


# Review 16.12.2026: Lernschleife gegen fehlerhafte und veraltete Daten absichern.

def _fresh(module, at: datetime = NOW, **extra) -> str:
    return json.dumps({"schema": module.SCHEMA, "updated_at": at.isoformat(), "checked_at": at.isoformat(), **extra})


def test_saved_verdict_without_the_cases_is_rejected(monkeypatch) -> None:
    """Kaputte Datei: Urteil "BESSER" bei 40 gespeichert, aber 0 von 40 Fällen vollständig -> kein Vorschlag."""
    got = {"trades": 40, "STOP_ENG": {"mean_diff_r": 0.5, "result": "BESSER"}}
    monkeypatch.setattr(stop_shadow, "summary", lambda s: _stop_summary(0, {"40": got}))
    with pytest.raises(ls.DatenFehler, match="0 fertig"):
        ls._stop({"x": 1})
    for bad in ({"7": {**got, "trades": 7}}, {"40": {**got, "trades": 3}}, {"40": "BESSER"}):
        monkeypatch.setattr(stop_shadow, "summary", lambda s, bad=bad: _stop_summary(45, bad))
        with pytest.raises(ls.DatenFehler):
            ls._stop({"x": 1})


def test_rejected_verdict_is_a_visible_error_in_the_report(tmp_path: Path, monkeypatch) -> None:
    got = {"trades": 40, "STOP_ENG": {"mean_diff_r": 0.5, "result": "BESSER"}}
    monkeypatch.setattr(stop_shadow, "summary", lambda s: _stop_summary(0, {"40": got}))
    (tmp_path / "data/journal").mkdir(parents=True)
    (tmp_path / stop_shadow.DEFAULT_PATH).write_text(_fresh(stop_shadow), encoding="utf-8")
    report = ls.build(ls.collect(tmp_path, NOW), [], NOW)
    stop = next(r for r in report["varianten"] if r["key"] == "stop_15m")
    assert stop["status"] == "FEHLER" and report["vorschlaege"] == []
    assert ls.push_text(report)[0] != "TIM lernt: Vorschlag"


def test_no_input_data_is_a_data_outage_not_collecting(tmp_path: Path) -> None:
    report = ls.build(ls.collect(tmp_path, NOW), [], NOW)
    assert report["datenausfall"] is True and report["fehler"] == 7
    assert all("fehlt" in r["fehler"] for r in report["varianten"])
    text = ls.render(report)
    assert "Datenausfall" in text and "sammeln noch" not in text
    title, body = ls.push_text(report)
    assert title == "TIM lernt: Datenausfall" and "sammeln noch" not in body
    assert ls.history_row(report)["n"] == {}  # ein Ausfall zählt nicht als Fortschritt


def test_stale_or_undated_state_is_an_error(tmp_path: Path) -> None:
    from src.dashboard import zonen_frueh
    (tmp_path / "data/journal").mkdir(parents=True)
    path = tmp_path / zonen_frueh.DEFAULT_PATH
    for content, needle in ((_fresh(zonen_frueh, NOW - ls.MAX_AGE - timedelta(minutes=1)), "veraltet"),
                            (_fresh(zonen_frueh, NOW + timedelta(hours=1)), "Zukunft"),
                            (json.dumps({"schema": zonen_frueh.SCHEMA}), "ohne Zeitstempel")):
        path.write_text(content, encoding="utf-8")
        row = next(r for r in ls.collect(tmp_path, NOW) if r["key"] == "einstieg_frueh")
        assert row["status"] == "FEHLER" and needle in row["fehler"], row


def test_fresh_state_is_read_and_errors_are_named_in_the_report(tmp_path: Path, monkeypatch) -> None:
    from src.dashboard import zonen_frueh
    monkeypatch.setattr(zonen_frueh, "bilanz", lambda s: {"urteil_ab": 30, "alle": {"n": 4}})
    (tmp_path / "data/journal").mkdir(parents=True)
    (tmp_path / zonen_frueh.DEFAULT_PATH).write_text(_fresh(zonen_frueh, NOW - timedelta(minutes=20)), encoding="utf-8")
    report = ls.build(ls.collect(tmp_path, NOW), [], NOW)
    frueh = next(r for r in report["varianten"] if r["key"] == "einstieg_frueh")
    assert frueh["status"] == "SAMMELT" and frueh["n"] == 4
    assert report["datenausfall"] is False and report["fehler"] == 6
    text = ls.render(report)
    assert "Datenfehler" in text and "Alle Varianten sammeln noch" not in text
    assert ls.push_text(report)[0] == "TIM lernt: Datenfehler"


# Codex-Prüfprotokoll 16.12.2026: getrennte Faktoren mit echten Stop-Dateien (kein Monkeypatch).

def _stop_state(n: int, offen: tuple[int, ...] = (), urteil: dict | None = None, alter: timedelta = timedelta(minutes=5)) -> dict:
    entries = [{"id": f"{i}-{v}", "base_id": f"t{i:03d}", "variant": v,
                "filled_at": f"2026-12-{1 + i // 10:02d}T{i % 10:02d}:00:00Z",
                "status": "OPEN" if i in offen else "CLOSED", "net_r": 0.1}
               for i in range(n) for v in stop_shadow.FACTORS]
    if urteil is None:
        urteil = {"40": {"trades": 40, "STOP_ENG": {"mean_diff_r": 0.12, "result": "BESSER"},
                         "STOP_WEIT": {"mean_diff_r": -0.1, "result": "NICHT_BELEGT"}}}
    return {"schema": stop_shadow.SCHEMA, "entries": entries, "journal": {}, "excluded": [], "skipped": [],
            "verdicts": urteil, "checked_at": (NOW - alter).isoformat()}


def _stop_report(tmp_path: Path, state: dict) -> tuple[dict, dict]:
    path = tmp_path / stop_shadow.DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    report = ls.build(ls.collect(tmp_path, NOW), [], NOW)
    return report, next(r for r in report["varianten"] if r["key"] == "stop_15m")


def test_real_file_valid_verdict_is_still_proposed(tmp_path: Path) -> None:
    report, stop = _stop_report(tmp_path, _stop_state(40))
    assert stop["status"] == "URTEIL_DA" and report["vorschlaege"] and "STOP_ENG" in report["vorschlaege"][0]
    title, text = ls.push_text(report)  # die übrigen Schatten fehlen im Testordner
    assert title == "TIM lernt: Vorschlag, aber Datenfehler" and "STOP_ENG" in text and "6 fehlen" in text


@pytest.mark.parametrize("state, needle", [
    (_stop_state(40, alter=timedelta(hours=7)), "veraltet"),
    (_stop_state(39), "nicht alle abgeschlossen"),
    (_stop_state(40, offen=(5,)), "nicht alle abgeschlossen"),
    (_stop_state(41, offen=(3,)), "nicht alle abgeschlossen"),  # 40 andere fertig, aber nicht die ersten 40
    (_stop_state(40, urteil={"40": {"STOP_ENG": {"mean_diff_r": 0.12, "result": "BESSER"}}}), "Umfang"),
    (_stop_state(40, urteil={"7": {"trades": 7, "STOP_ENG": {"mean_diff_r": 0.12, "result": "BESSER"}}}), "Prüfzeitpunkt"),
])
def test_real_file_without_the_proof_gives_no_proposal(tmp_path: Path, state: dict, needle: str) -> None:
    report, stop = _stop_report(tmp_path, state)
    assert stop["status"] == "FEHLER" and needle in stop["fehler"], stop
    assert report["vorschlaege"] == [] and "Vorschlag" not in ls.push_text(report)[0]


def test_push_names_missing_broken_and_stale_separately(tmp_path: Path) -> None:
    from src.dashboard import zonen_frueh
    (tmp_path / "data/journal").mkdir(parents=True)
    (tmp_path / stop_shadow.DEFAULT_PATH).write_text("{kaputt", encoding="utf-8")
    (tmp_path / zonen_frueh.DEFAULT_PATH).write_text(_fresh(zonen_frueh, NOW - timedelta(hours=9)), encoding="utf-8")
    report = ls.build(ls.collect(tmp_path, NOW), [], NOW)
    title, text = ls.push_text(report)
    assert title == "TIM lernt: Datenausfall" and "5 fehlen" in text and "1 defekt" in text and "1 veraltet" in text
    assert "5 fehlen, 1 defekt, 1 veraltet" in ls.render(report)


def test_real_file_odd_keys_and_80_without_its_cases(tmp_path: Path) -> None:
    good = _stop_state(40)["verdicts"]["40"]
    _, stop = _stop_report(tmp_path, _stop_state(40, urteil={"abc": good}))
    assert stop["status"] == "FEHLER" and stop["fehlerart"] == "widerspruch"
    _, stop = _stop_report(tmp_path, _stop_state(60, urteil={"40": good, "80": {**good, "trades": 80}}))
    assert stop["status"] == "FEHLER" and "Urteil bei 80" in stop["fehler"]
    _, stop = _stop_report(tmp_path, {**_stop_state(40), "verdicts": ["40"]})
    assert stop["status"] == "FEHLER" and stop["fehlerart"] == "defekt"
