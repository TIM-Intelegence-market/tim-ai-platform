"""Wochenbericht der Lernschleife: Sonntags ein kurzer Bericht an Uzi, höchstens eine Ja/Nein-Frage.

Uzi, 04.11.2026 ("go" zu Vorschlag 2): TIM wertet jede Woche selbst alle Papier-Journale aus, schlägt
höchstens einen Filter vor, rechnet ihn nach, und Uzi sagt nur ja oder nein.

Die Rechenarbeit macht F11 (``self_improve``): vier feste Filter aus den Trade-Lehren, Rückblick, 30 Tage
Vorwärtsfenster, ein Urteil mit Bonferroni-Bootstrap. Dieses Modul fasst das Ergebnis der Wochenrunde
zusammen und legt Uzi **höchstens einen** Filter zur Entscheidung vor: einen, der sein Vorwärtsfenster
bestanden hat und noch nicht entschieden ist. Alles andere steht nur zur Information im Bericht.

Uzis Antwort wird mit ``record_decision`` im Lern-Log festgehalten (Hash-Kette). Ein Ja ändert TIM nicht
von selbst: Es ist der Auftrag, den Filter per Pull Request ins Papier-Journal einzubauen. Ein Nein beendet
den Filter für diese Fassung. Keine Daten ab 2025 als Holdout, kein Echtgeld.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from src.research_lab.workshop import self_improve as si

VERSION = "wochenbericht/1.0"
ANSWERS = ("ja", "nein")
JOURNAL_LABELS = {
    "tim_plan_journal": "TIM 30m", "tim_plan_journal_struct": "Struktur 30m", "tim_plan_journal_short": "15m",
    "tim_plan_journal_mid": "1h", "tim_plan_journal_long": "1d", "tim_plan_journal_vp": "VP 30m",
}
STATUS_WORDS = {
    "beobachtung": "wird beobachtet",
    "bestanden": "bestanden",
    "nicht_bestanden": "nicht bestanden",
    "zu_wenig": "zu wenige neue Trades, neues Fenster",
    "rueckblick_dagegen": "Rückblick spricht dagegen (gestrichene Trades lagen im Plus)",
    "trifft_fast_alle": "würde fast alle Trades streichen, kein sinnvoller Filter",
    "beobachtet nicht": "noch kein Anlass",
    "uebernommen": "von Uzi angenommen, Einbau per PR",
    "abgelehnt": "von Uzi abgelehnt",
}


def _r(value: float) -> str:
    return f"{value:+.2f}".replace(".", ",") + " R"


def _date(value: str) -> str:
    moment = si._time(value).astimezone(_local())
    return moment.strftime("%d.%m.")


def _local():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Europe/Berlin")


def decisions(events: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Uzi's answer per filter (the filter's current hash only; a changed filter is a new question)."""
    out: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("event") == "decision" and event.get("filter") in si.FILTERS \
                and event.get("filter_hash") == si.filter_hash(event["filter"]):
            out[event["filter"]] = dict(event)
    return out


def passed(events: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Filters with a passed forward verdict, with that verdict."""
    out = {}
    for key, history in si.windows(events).items():
        for window in history:
            if window["verdict"] and window["verdict"].get("verdict") == "bestanden":
                out[key] = window["verdict"]
    return out


def record_decision(log: si.LearningLog, key: str, answer: str, *, by: str, reference: str,
                    at: datetime) -> dict[str, Any]:
    """Write Uzi's yes or no. Only a passed, undecided filter can be decided; nothing in TIM changes here."""
    answer = answer.strip().lower()
    if key not in si.FILTERS:
        raise ValueError(f"unbekannter Filter {key!r}")
    if answer not in ANSWERS:
        raise ValueError("Antwort muss ja oder nein sein")
    if not reference.strip():
        raise ValueError("Beleg fehlt (wo und wann Uzi geantwortet hat)")
    events = log.events()
    if key not in passed(events):
        raise ValueError(f"{key} hat kein bestandenes Vorwärtsfenster, es gibt nichts zu entscheiden")
    if key in decisions(events):
        raise ValueError(f"{key} ist schon entschieden ({decisions(events)[key]['answer']})")
    return log.append({"event": "decision", "filter": key, "filter_hash": si.filter_hash(key), "answer": answer,
                       "by": by, "reference": reference.strip(), "at": si._iso(at), "changes_tim": False,
                       "next": "Pull Request: Filter ins Papier-Journal einbauen" if answer == "ja" else "keiner"})


def proposal(events: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """At most one filter for Uzi: passed and undecided; the one whose dropped trades lost most per trade."""
    open_ = {k: v for k, v in passed(events).items() if k not in decisions(events)}
    if not open_:
        return None
    key = min(sorted(open_), key=lambda k: open_[k]["figures"]["dropped_mean_r"])
    figures = open_[key]["figures"]
    return {"filter": key, "text": si.FILTERS[key].text, "figures": figures, "waiting": sorted(set(open_) - {key})}


def _gedaechtnis(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """G4: Fehler im Gedächtnis. Nur lesen; ein Fehler hier darf den Wochenbericht nie stoppen."""
    try:
        from src.research_lab import gedaechtnis, gedaechtnis_fehler
        aussagen = gedaechtnis.laden()
        return {**gedaechtnis_fehler.finde(aussagen, trades),
                "tabelle": gedaechtnis_fehler.ergebnistabelle(aussagen, trades),
                "score": gedaechtnis_fehler.score_vergleich(trades),
                "bausteine": gedaechtnis_fehler.bausteine(trades)}
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


def _regeln(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """R1: Ergebnis je Regel-Baustein. Nur zählen; ein Fehler hier darf den Wochenbericht nie stoppen."""
    try:
        from src.research_lab import regel_ergebnis
        return regel_ergebnis.tabelle(trades)
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


def _volltreffer(trades: Sequence[Mapping[str, Any]], since: datetime) -> dict[str, Any] | None:
    """Volltreffer-Akte (07.12.2026): Volltreffer neben Teilziel und Verlierern. Darf den Bericht nie stoppen."""
    try:
        from src.research_lab import volltreffer
        return volltreffer.bericht(trades, seit=since)
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


def _zonen(level_watch: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Zonen und Orderflow (07.12.2026): Haltequote je Druck der ersten Minuten. Darf den Bericht nie stoppen."""
    if not level_watch:
        return None
    try:
        from src.research_lab import zonen_reaktion
        return zonen_reaktion.auswerten(level_watch.get("visits") or [])
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


def _zonen_urteil(stand: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Zonen-Urteil (07.12.2026): Papier-Trades aus gescheiterten Zonen. Darf den Bericht nie stoppen."""
    if not stand:
        return None
    try:
        from src.dashboard import zonen_urteil
        return zonen_urteil.bilanz(stand)
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


def _zonen_frueh(stand: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """S49 (08.12.2026): Papier-Schatten Früh-Einstieg bei Erschöpfung. Darf den Bericht nie stoppen."""
    if not stand:
        return None
    try:
        from src.dashboard import zonen_frueh
        return zonen_frueh.bilanz(stand)
    except Exception as exc:  # sichtbar machen statt still verschwinden
        return {"fehler": f"{type(exc).__name__}: {exc}"[:120]}


STOP_SHADOW_NAMES = {"STOP_ENG": "engerer Stop", "STOP_WEIT": "weiterer Stop"}
STOP_SHADOW_RESULTS = {"BESSER": "besser", "SCHLECHTER": "schlechter", "NICHT_BELEGT": "kein belegter Unterschied",
                       "ZU_WENIG_TAGE": "zu wenige Tage für ein Urteil"}


def _stop_shadow_line(stops: Mapping[str, Any]) -> str:
    """R3 (07.12.2026): progress only until the frozen verdict exists, then the verdict with band and stress test."""
    verdicts = stops.get("verdicts") or {}
    ran = f" Letzter Lauf {_date(stops['checked_at'])}." if stops.get("checked_at") else " Noch kein Lauf."
    left_out = ran + f" Nicht gewertet: {stops.get('data_gaps', 0)} mit Datenlücke, {stops.get('excluded', 0)} ausgeschlossen, {stops.get('skipped', 0)} unvollständig."
    if not verdicts:
        return (f"Schatten Stop-Varianten (15m): {stops['complete']} von {stops['target']} Trades, Urteil bei {stops['target']}. "
                "Bis dahin keine Zwischenzahlen." + left_out)
    trades = max(verdicts, key=int)
    parts = []
    for name, label in STOP_SHADOW_NAMES.items():
        got = verdicts[trades][name]
        parts.append(f"{label} {STOP_SHADOW_RESULTS.get(got['result'], got['result'])} ({_r(got['mean_diff_r'])} je Trade"
                     + (f", Band {_r(got['band_low'])} bis {_r(got['band_high'])}, doppelte Kosten {_r(got['stress_mean_diff_r'])}, "
                        f"{got['days']} Tage" if "band_low" in got else "") + ")")
    return (f"Schatten Stop-Varianten (15m): Urteil nach {trades} Trades: " + "; ".join(parts) + "." + left_out
            + " Eine Übernahme bleibt Uzis Entscheidung.")


def build(journals: Mapping[str, Mapping[str, Any]], learning: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
          now: datetime, exit_shadow: Mapping[str, Any] | None = None,
          stop_shadow: Mapping[str, Any] | None = None, level_watch: Mapping[str, Any] | None = None,
          zonen_urteil: Mapping[str, Any] | None = None, zonen_frueh: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The week in numbers. ``learning`` is the report of ``self_improve.step`` from the same round."""
    since = now - timedelta(days=7)
    trades = si.closed(journals)
    rows = []
    for name in journals:
        mine = [t for t in trades if t["_journal"] == name]
        week = [t for t in mine if t.get("closed_at") and since <= si._time(t["closed_at"]) < now]
        rows.append({"journal": name, "label": JOURNAL_LABELS.get(name, name), "closed": len(mine),
                     "net_r": round(sum(float(t["net_r"]) for t in mine), 3), "week_closed": len(week),
                     "week_net_r": round(sum(float(t["net_r"]) for t in week), 3)})
    decided = decisions(events)
    open_windows = si.windows(events)
    filters = []
    for key, item in (learning.get("filters") or {}).items():
        state = item.get("status", "beobachtet nicht")
        if key in decided:
            state = "uebernommen" if decided[key]["answer"] == "ja" else "abgelehnt"
        line = {"filter": key, "text": item.get("text", ""), "status": state,
                "lookback": item.get("lookback") or {}}
        history = open_windows.get(key) or []
        if state == "beobachtung" and history and history[-1]["verdict"] is None:
            start, end = si._time(history[-1]["start"]), si._time(history[-1]["end"])
            line["window_end"] = history[-1]["end"]
            line["fresh"] = sum(1 for t in trades if t.get("created_at") and start <= si._time(t["created_at"]) < end)
        filters.append(line)
    year, week, _ = now.astimezone(_local()).isocalendar()
    return {"version": VERSION, "week": f"{year}-W{week:02d}", "at": si._iso(now), "journals": rows,
            "trades": len(trades), "week_trades": sum(r["week_closed"] for r in rows),
            "week_net_r": round(sum(r["week_net_r"] for r in rows), 3), "filters": filters,
            "proposal": proposal(events), "changes_tim": False,
            "exit_shadow": (exit_shadow or {}).get("summary"), "stop_shadow": (stop_shadow or {}).get("summary"),
            "gedaechtnis": _gedaechtnis(trades),
            "regeln": _regeln(trades),
            "volltreffer": _volltreffer(trades, since),
            "zonen": _zonen(level_watch),
            "zonen_urteil": _zonen_urteil(zonen_urteil),
            "zonen_frueh": _zonen_frueh(zonen_frueh)}


def render(report: Mapping[str, Any]) -> str:
    """Short German text for Uzi (fits a phone screen)."""
    lines = [f"# TIM lernt: Woche {report['week']}", ""]
    lines.append(f"Diese Woche {report['week_trades']} Papier-Trades geschlossen, zusammen {_r(report['week_net_r'])} "
                 f"nach Kosten. Insgesamt {report['trades']} Trades ausgewertet.")
    lines.append("")
    for row in report["journals"]:
        if row["closed"]:
            lines.append(f"- {row['label']}: Woche {row['week_closed']} Trades {_r(row['week_net_r'])}, "
                         f"gesamt {row['closed']} Trades {_r(row['net_r'])}")
    lines.append("")
    pick = report.get("proposal")
    if pick:
        f = pick["figures"]
        lines.append(f"**Deine Entscheidung (ja/nein):** Filter „{pick['text']}“ ins Papier-Journal übernehmen?")
        lines.append(f"Nachgerechnet auf {f['trades']} neuen Trades nach dem Start: die {f['dropped']} gestrichenen "
                     f"Trades brachten {_r(f['dropped_net_r'])} ({_r(f['dropped_mean_r'])} je Trade, Band "
                     f"{_r(f['interval'][0])} bis {_r(f['interval'][1])}, Glückstest mit Bonferroni bestanden).")
        lines.append("Ja = TIM baut den Filter per PR ins Papier-Journal ein (kein Echtgeld). Nein = Filter ist erledigt.")
        if pick["waiting"]:
            lines.append(f"Danach warten noch: {', '.join(pick['waiting'])}.")
    else:
        lines.append("**Keine Entscheidung nötig.** Kein Filter hat diese Woche seinen Test bestanden.")
    lines.append("")
    lines.append("Filter im Test:")
    for line in report["filters"]:
        detail = STATUS_WORDS.get(line["status"], line["status"])
        if line.get("window_end"):
            detail += f" bis {_date(line['window_end'])}, {line.get('fresh', 0)} neue Trades bisher"
        look = line["lookback"]
        if look.get("dropped"):
            detail += f" (Rückblick: {look['dropped']} gestrichen, {_r(look['dropped_net_r'])})"
        lines.append(f"- {line['text']}: {detail}")
    shadow = report.get("exit_shadow")
    if shadow:
        lines.append("")
        lines.append(f"Schatten-Journal Läufer (MID 1h): {shadow['trades']} von {shadow['target']} Trades mit TP2. "
                     f"Läufer gegen festen TP3 {_r(shadow['LAEUFER']['vs_fest'])}, mit Orderflow-Filter "
                     f"{_r(shadow['OF_LAEUFER']['vs_fest'])}, weiter Stop {_r(shadow['LAEUFER_WEIT']['vs_fest'])}.")
    stops = report.get("stop_shadow")
    if stops:
        lines.append("")
        lines.append(_stop_shadow_line(stops))
    fehler = report.get("gedaechtnis")
    if fehler and fehler.get("fehler"):
        lines.append("")
        lines.append(f"Fehler im Gedächtnis: Fehlerfinder nicht gelaufen ({fehler['fehler']}).")
    elif fehler:
        from src.research_lab import gedaechtnis_fehler
        lines.append("")
        lines.extend(gedaechtnis_fehler.render(fehler))
        for block in (gedaechtnis_fehler.render_tabelle(fehler.get("tabelle") or []),
                      gedaechtnis_fehler.render_score(fehler["score"]) if fehler.get("score") else [],
                      gedaechtnis_fehler.render_bausteine(fehler.get("bausteine") or [])):
            if block:
                lines.append("")
                lines.extend(block)
    regeln = report.get("regeln")
    if regeln and regeln.get("fehler"):
        lines.append("")
        lines.append(f"Ergebnis je Regel-Baustein: nicht gelaufen ({regeln['fehler']}).")
    elif regeln:
        try:
            from src.research_lab import regel_ergebnis
            block = regel_ergebnis.render(regeln)
        except Exception as exc:  # der Bericht darf an diesem Block nie scheitern
            block = [f"Ergebnis je Regel-Baustein: nicht gelaufen ({type(exc).__name__})."]
        if block:
            lines.append("")
            lines.extend(block)
    voll = report.get("volltreffer")
    if voll and voll.get("fehler"):
        lines.append("")
        lines.append(f"Volltreffer-Akte: nicht gelaufen ({voll['fehler']}).")
    elif voll:
        try:
            from src.research_lab import volltreffer
            block = volltreffer.render(voll)
        except Exception as exc:  # der Bericht darf an diesem Block nie scheitern
            block = [f"Volltreffer-Akte: nicht gelaufen ({type(exc).__name__})."]
        if block:
            lines.append("")
            lines.extend(block)
    zonen = report.get("zonen")
    if zonen and zonen.get("fehler"):
        lines.append("")
        lines.append(f"Zonen und Orderflow: nicht gelaufen ({zonen['fehler']}).")
    elif zonen:
        try:
            from src.research_lab import zonen_reaktion
            block = zonen_reaktion.render(zonen)
        except Exception as exc:  # der Bericht darf an diesem Block nie scheitern
            block = [f"Zonen und Orderflow: nicht gelaufen ({type(exc).__name__})."]
        if block:
            lines.append("")
            lines.extend(block)
    urteil = report.get("zonen_urteil")
    if urteil and urteil.get("fehler"):
        lines.append("")
        lines.append(f"Zonen-Urteil: nicht gelaufen ({urteil['fehler']}).")
    elif urteil:
        try:
            from src.dashboard import zonen_urteil
            block = zonen_urteil.render(urteil)
        except Exception as exc:  # der Bericht darf an diesem Block nie scheitern
            block = [f"Zonen-Urteil: nicht gelaufen ({type(exc).__name__})."]
        if block:
            lines.append("")
            lines.extend(block)
    frueh = report.get("zonen_frueh")
    if frueh and frueh.get("fehler"):
        lines.append("")
        lines.append(f"Früh-Einstieg (S49): nicht gelaufen ({frueh['fehler']}).")
    elif frueh:
        try:
            from src.dashboard import zonen_frueh
            block = zonen_frueh.render(frueh)
        except Exception as exc:  # der Bericht darf an diesem Block nie scheitern
            block = [f"Früh-Einstieg (S49): nicht gelaufen ({type(exc).__name__})."]
        if block:
            lines.append("")
            lines.extend(block)
    lines.append("")
    lines.append("Nur Papier. TIM ändert nichts ohne dein Ja; Holdout 2025 bleibt gesperrt.")
    return "\n".join(lines) + "\n"
