"""Tägliche Lernschleife mit Schiedsrichter (Uzi 11.12.2026 "go schleife": "TIM soll sich jeden Tag besser machen").

Jeden Morgen schaut die Werkstatt auf alle Regel-Varianten, die schon als Papier-Schatten mitlaufen, und schreibt
Uzi einen kurzen Morgenbericht (``reports/tag_JJJJ-MM-TT.md``). Es gibt keine zweite Pipeline: gelesen werden nur die
vorhandenen Schatten-Dateien, jede mit ihrer eigenen, vorab festgelegten Regel.

Varianten (je Regel-Baustein, Stand 11.12.2026):

- Ausstieg: Läufer-Varianten neben dem festen TP3 (``exit_shadow``, 30 Trades mit TP2), gepaart auf denselben Trades.
- Stop: engerer und weiterer Stop neben dem 15m-Stop (``stop_shadow``, eingefrorenes Urteil bei 40 Trades).
- Einstieg: Früh-Einstieg bei Erschöpfung neben dem Zonen-Urteil (``zonen_frueh``, 30 Trades).
- Neue Regeln: Pullback mit dem Trend (``pullback_schatten``, 30), Fehlausbruch/Ausbruch-Rücktest (``setup_schatten``,
  40 je Familie, eigener Abbruch).

Schiedsrichter (vorab festgelegt, ändert sich nicht mit den Ergebnissen):

1. Vor dem Zielwert zeigt der Bericht je Variante nur Fortschritt (Fälle, neu seit gestern, geschätzte Wochen bis zum
   Urteil), keine R-Zahlen. Wer jeden Morgen Zwischenstände sieht, übernimmt sonst Zufall.
2. Erst ab dem Zielwert stehen die Zahlen im Bericht ("Urteil fällig").
3. Einen Vorschlag zur Übernahme gibt es nur, wenn ein eingefrorenes Urteil der Variante "besser" sagt (heute: Stop-
   Schatten, Band und doppelte Kosten). Für die übrigen heißt "Urteil fällig": Studien-Prüfer und Codex prüfen nach der
   jeweiligen Regel, dann entscheidet Uzi.
4. Der Bericht ändert nichts an TIM: keine Regel, keine Order, kein Echtgeld, kein Holdout.
5. Daten werden nicht geglaubt (Review 16.12.2026): eine fehlende, kaputte oder veraltete Schatten-Datei (Stand älter als
   ``MAX_AGE``) ist eine sichtbare Fehlerzeile; ein gespeichertes Urteil zählt nur, wenn die Datei die Fälle dazu auch
   hat. Ist keine Variante lesbar, meldet der Bericht einen Datenausfall statt "alle sammeln noch".

Der Verlauf (``reports/lernschleife_verlauf.jsonl``, eine Zeile je Tag) liefert "neu seit gestern" und das Tempo.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

VERSION = "lernschleife-tag/1"
HISTORY = "lernschleife_verlauf.jsonl"
MAX_AGE = timedelta(hours=6)  # die Schatten schreiben alle paar Minuten; älter heißt: Dienst oder Daten stehen
FUTURE_SLACK = timedelta(minutes=10)


class DatenFehler(Exception):
    """Eingangsdaten fehlen, sind veraltet oder widersprechen sich: sichtbar melden, nie als Fortschritt zählen."""

    def __init__(self, text: str, art: str = "widerspruch") -> None:
        super().__init__(text)
        self.art = art  # fehlt | veraltet | widerspruch (alles andere, was nicht lesbar ist: defekt)


FEHLERARTEN = (("fehlt", "fehlen"), ("defekt", "defekt"), ("veraltet", "veraltet"), ("widerspruch", "widersprüchlich"))


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _r(value: float | None) -> str:
    return "–" if value is None else f"{value:+.2f} R".replace(".", ",")


def _family(key: str, rule: str, label: str, n: int, target: int, **extra: Any) -> dict[str, Any]:
    return {"key": key, "baustein": rule, "label": label, "n": int(n), "target": int(target),
            "status": "URTEIL_FAELLIG" if n >= target else "SAMMELT", "numbers": None, "vorschlag": None, **extra}


def _exit(state: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    from src.dashboard import exit_shadow
    if not state:
        return []
    s = exit_shadow.summary(state)
    fam = _family("ausstieg_laeufer", "Ausstieg", "Läufer statt festem Ziel 3 (1h-Pläne)", s["trades"], s["target"])
    if fam["status"] == "URTEIL_FAELLIG":
        fam["numbers"] = {name: {"gegen_grundregel_r": s[name]["vs_fest"], "geschlossen": s[name]["closed"]}
                          for name in ("LAEUFER", "LAEUFER_WEIT", "OF_LAEUFER") if name in s}
    return [fam]


def _stop(state: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    from src.dashboard import stop_shadow
    if not state:
        return []
    s = stop_shadow.summary(state)
    fam = _family("stop_15m", "Stop", "engerer / weiterer Stop (15m-Pläne)", s["complete"], s["target"])
    verdicts = s.get("verdicts") or {}
    looks = {str(x) for x in stop_shadow.LOOKS}
    for key, got in verdicts.items():  # dieselben Nachweise wie bei der Urteilsrechnung, sonst ist die Datei kaputt
        if key not in looks:
            why = "kein vorab festgelegter Prüfzeitpunkt"
        elif not isinstance(got, Mapping) or got.get("trades") != int(key):
            why = "Umfang des Urteils fehlt oder passt nicht"
        elif stop_shadow.sample(state, int(key)) is None:
            why = (f"die ersten {key} Fälle sind nicht alle abgeschlossen ({s['complete']} fertig)")
        else:
            continue
        raise DatenFehler(f"Urteil bei {key} gespeichert, aber {why}: unplausibel, kein Vorschlag")
    if s.get("ended"):
        fam["status"] = "BEENDET"
    if verdicts:
        last = verdicts[max(verdicts, key=int)]
        fam["status"] = "URTEIL_DA"
        fam["numbers"] = {name: {"je_trade_r": last[name]["mean_diff_r"], "ergebnis": last[name]["result"]}
                          for name in ("STOP_ENG", "STOP_WEIT") if name in last}
        better = [name for name, got in fam["numbers"].items() if got["ergebnis"] == "BESSER"]
        if better:
            fam["vorschlag"] = f"{' und '.join(better)} hat das eingefrorene Urteil bestanden: Übernahme prüfen lassen."
    elif fam["status"] == "URTEIL_FAELLIG":
        fam["status"] = "SAMMELT"  # 40 vollständige, aber das Urteil braucht 40 geschlossene: der Schatten rechnet es selbst
    return [fam]


def _simple(key: str, rule: str, label: str, b: Mapping[str, Any] | None, group: str = "alle",
            target: int | None = None) -> dict[str, Any] | None:
    if not b:
        return None
    g = b.get(group) or {}
    fam = _family(key, rule, label, g.get("n") or 0, target or b.get("urteil_ab") or 30)
    if fam["status"] == "URTEIL_FAELLIG":
        fam["numbers"] = {"summe_r": g.get("summe_r"), "mittel_r": g.get("mittel_r"), "gewinner": g.get("gewinner")}
    return fam


def _setups(b: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not b:
        return []
    out = []
    labels = {"FAV": "Fehlausbruch am Vortagesrand", "AAR": "Ausbruch mit Rücktest"}
    for name in ("FAV", "AAR"):
        fam = _simple(f"setup_{name.lower()}", "Neue Regel", labels[name], b.get(name) or {}, "mit_gegenspieler",
                      target=int(b.get("urteil_ab") or 40))
        if fam is None:
            continue
        if name in (b.get("beendet") or []):
            fam["status"] = "BEENDET"
        out.append(fam)
    return out


def collect(root: Path, now: datetime | None = None) -> list[dict[str, Any]]:
    """All variant shadows under ``root/data/journal``; a missing, broken or stale file becomes a visible error line."""
    from src.dashboard import (
        exit_shadow,
        lagebild,
        lsob_schatten,
        pullback_schatten,
        setup_schatten,
        stop_shadow,
        zonen_frueh,
    )
    journal = Path(root)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    def guarded(key: str, make: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return [f for f in make() if f]
        except DatenFehler as exc:
            return [{"key": key, "status": "FEHLER", "fehlerart": exc.art, "fehler": str(exc)[:200]}]
        except Exception as exc:  # noqa: BLE001 - sichtbar machen statt still verschwinden
            return [{"key": key, "status": "FEHLER", "fehlerart": "defekt", "fehler": f"{type(exc).__name__}: {exc}"[:160]}]

    def read(module: Any) -> dict[str, Any] | None:
        """Nur lesen: die ``laden()`` der Schatten verschieben eine kaputte Datei nach .bak, das darf der Bericht nie."""
        path = journal / module.DEFAULT_PATH
        if not path.is_file():
            raise DatenFehler(f"{path.name} fehlt: keine Eingangsdaten", "fehlt")
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("schema") != module.SCHEMA:
            raise ValueError(f"{path.name}: kein {module.SCHEMA}")
        stamp = _stamp(state.get("updated_at") or state.get("checked_at"))
        if stamp is None:
            raise DatenFehler(f"{path.name}: ohne Zeitstempel, Alter unbekannt", "veraltet")
        if stamp > now + FUTURE_SLACK:
            raise DatenFehler(f"{path.name}: Zeitstempel {stamp.isoformat()} liegt in der Zukunft", "veraltet")
        if now - stamp > MAX_AGE:
            hours = (now - stamp).total_seconds() / 3600
            raise DatenFehler(f"{path.name}: veraltet, letzter Stand vor {hours:.0f} Stunden", "veraltet")
        return state

    def frueh() -> list[dict[str, Any]]:
        state = read(zonen_frueh)
        return [_simple("einstieg_frueh", "Einstieg", "Früh-Einstieg bei Erschöpfung statt Zonen-Urteil",
                        zonen_frueh.bilanz(state)) if state else None]

    def pullback() -> list[dict[str, Any]]:
        state = read(pullback_schatten)
        return [_simple("pullback", "Neue Regel", "Rücksetzer mit dem Trend", pullback_schatten.bilanz(state)) if state else None]

    def lage() -> list[dict[str, Any]]:
        state = read(lagebild)
        if not state:
            return []
        b = lagebild.bilanz(state)
        return [_simple("lagebild", "Ausstieg", "Lagebild: Läufer bis zur nächsten großen Zone statt fest 1,5/3 R",
                        {**b, "alle": (b.get("vergleich") or {}).get("laeufer")})]

    def lsob() -> list[dict[str, Any]]:
        state = read(lsob_schatten)
        return [_simple("lsob", "Neue Regel", "LSOB: Liquidity Sweep + Order Block (Claudius Vertesi)",
                        lsob_schatten.bilanz(state)) if state else None]

    def setups() -> list[dict[str, Any]]:
        state = read(setup_schatten)
        return _setups(setup_schatten.bilanz(state)) if state else []

    out: list[dict[str, Any]] = []
    out += guarded("ausstieg_laeufer", lambda: _exit(read(exit_shadow)))
    out += guarded("stop_15m", lambda: _stop(read(stop_shadow)))
    out += guarded("einstieg_frueh", frueh)
    out += guarded("pullback", pullback)
    out += guarded("lagebild", lage)
    out += guarded("lsob", lsob)
    out += guarded("setups", setups)
    return out


def read_history(path: Path) -> list[dict[str, Any]]:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and isinstance(row.get("n"), dict):
            rows.append(row)
    return rows


def _pace(key: str, n: int, today: date, history: Sequence[Mapping[str, Any]]) -> tuple[int | None, float | None]:
    """(new since the last earlier day, cases per day since the first earlier day that knew ``key``)."""
    earlier = [h for h in history if h.get("tag", "") < today.isoformat() and key in h["n"]]
    if not earlier:
        return None, None
    first, last = earlier[0], earlier[-1]
    days = (today - date.fromisoformat(first["tag"])).days
    return n - int(last["n"][key]), ((n - int(first["n"][key])) / days if days > 0 else None)


def build(families: Sequence[Mapping[str, Any]], history: Sequence[Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    today = now.date()
    rows = []
    for fam in families:
        row = dict(fam)
        if "n" in row:
            row["neu"], per_day = _pace(row["key"], row["n"], today, history)
            left = row["target"] - row["n"]
            row["wochen_bis_urteil"] = (round(left / per_day / 7, 1) if row["status"] == "SAMMELT" and per_day and left > 0
                                        else None)
        rows.append(row)
    errors = [r for r in rows if r.get("status") == "FEHLER"]
    readable = [r for r in rows if "n" in r]
    return {"version": VERSION, "tag": today.isoformat(), "at": now.isoformat(), "varianten": rows,
            "vorschlaege": [r["vorschlag"] for r in rows if r.get("vorschlag")],
            "neu_gesamt": sum(r.get("neu") or 0 for r in rows), "fehler": len(errors),
            "datenausfall": not readable, "aendert_tim": False}


def history_row(report: Mapping[str, Any]) -> dict[str, Any]:
    return {"tag": report["tag"], "n": {r["key"]: r["n"] for r in report["varianten"] if "n" in r}}


STATUS = {"SAMMELT": "sammelt", "URTEIL_FAELLIG": "Urteil fällig", "URTEIL_DA": "Urteil da", "BEENDET": "beendet",
          "FEHLER": "Fehler"}


SHOWS_NUMBERS = ("URTEIL_FAELLIG", "URTEIL_DA", "BEENDET")


def render(report: Mapping[str, Any]) -> str:
    """Kurzer deutscher Text fürs Handy: Ergebnis, Problem, nächster Schritt."""
    rows = report["varianten"]
    errors = [r for r in rows if r.get("status") == "FEHLER"]
    lines = [f"# TIM lernt: Morgenbericht {report['tag']}", ""]
    if not any("n" in r for r in rows):
        lines += ["**Ergebnis:** Datenausfall. Keine Variante konnte gelesen werden, heute gibt es keinen Lernstand.", ""]
    elif report["vorschlaege"]:
        lines += ["**Ergebnis:** Es gibt einen Vorschlag.", *[f"- {v}" for v in report["vorschlaege"]], ""]
    else:
        due = [r for r in rows if r.get("status") == "URTEIL_FAELLIG"]
        if due:
            tail = f"{len(due)} Variante(n) haben genug Fälle, das Urteil wird geprüft."
        elif errors:
            tail = "Die lesbaren Varianten sammeln noch Fälle."
        else:
            tail = "Alle Varianten sammeln noch Fälle."
        lines.append("**Ergebnis:** Kein Vorschlag. " + tail)
        lines.append("")
    if errors:
        lines += [f"**Datenfehler:** {fehler_text(rows)}. Diese Varianten zählen heute nicht.", ""]
    lines.append(f"Neu seit gestern: {report['neu_gesamt']} Fälle.")
    lines.append("")
    for r in rows:
        if r.get("status") == "FEHLER":
            lines.append(f"- {r['key']}: nicht gelesen ({r.get('fehler')})")
            continue
        text = f"- {r['baustein']}, {r['label']}: {r['n']} von {r['target']}, {STATUS.get(r['status'], r['status'])}"
        if r.get("neu"):
            text += f", +{r['neu']} seit gestern"
        if r.get("wochen_bis_urteil") is not None:
            text += f", etwa {str(r['wochen_bis_urteil']).replace('.', ',')} Wochen bis zum Urteil"
        if r.get("numbers") and r["status"] in SHOWS_NUMBERS:  # Regel 1: nie Zahlen, solange gesammelt wird
            parts = []
            for name, got in r["numbers"].items():
                if isinstance(got, Mapping):
                    value = got.get("gegen_grundregel_r", got.get("je_trade_r"))
                    parts.append(f"{name} {_r(value)}" + (f" ({got['ergebnis']})" if got.get("ergebnis") else ""))
            if not parts:
                parts.append(f"Summe {_r(r['numbers'].get('summe_r'))}, Schnitt {_r(r['numbers'].get('mittel_r'))}")
            text += ": " + ", ".join(parts)
        lines.append(text)
    lines += ["", ("**Problem:** Vor dem Zielwert zeigt der Bericht absichtlich keine Gewinne oder Verluste. "
                   "Wenige Fälle sind Zufall; wer täglich nachstellt, lernt nur Rauschen."), "",
              ("**Nächste Schritte:** Nichts zu tun. Ein Vorschlag kommt nur, wenn eine Variante ihr vorab "
               "festgelegtes Urteil besteht. TIM ändert sich dadurch nicht von selbst, Echtgeld bleibt gesperrt.")]
    return "\n".join(lines) + "\n"


def fehler_text(rows: Sequence[Mapping[str, Any]]) -> str:
    """Ausfälle getrennt gezählt, z. B. "2 fehlen, 1 defekt"."""
    count: dict[str, int] = {}
    for r in rows:
        if r.get("status") == "FEHLER":
            art = r.get("fehlerart") or "defekt"
            count[art] = count.get(art, 0) + 1
    return ", ".join(f"{count[art]} {word}" for art, word in FEHLERARTEN if count.get(art))


def push_text(report: Mapping[str, Any]) -> tuple[str, str]:
    """(Titel, Text) für die Handy-Meldung."""
    rows = [r for r in report["varianten"] if "n" in r]
    errors = fehler_text(report["varianten"])
    if not rows:
        return ("TIM lernt: Datenausfall",
                f"Keine Variante lesbar ({errors}). Heute kein Lernstand, Schatten-Dateien prüfen.")
    if errors:
        title = "TIM lernt: Vorschlag, aber Datenfehler" if report["vorschlaege"] else "TIM lernt: Datenfehler"
        return (title, f"Ausfälle: {errors}. {len(rows)} Variante(n) lesbar. "
                + (" ".join(report["vorschlaege"]) if report["vorschlaege"] else "Kein Vorschlag.")[:300])
    if report["vorschlaege"]:
        return "TIM lernt: Vorschlag", " ".join(report["vorschlaege"])[:400]
    due = sum(1 for r in rows if r["status"] == "URTEIL_FAELLIG")
    return ("TIM lernt: Morgenbericht",
            f"{len(rows)} Varianten laufen, {report['neu_gesamt']} neue Fälle seit gestern. "
            + (f"{due} mit genug Fällen, Urteil wird geprüft." if due else "Kein Vorschlag, alle sammeln noch."))
