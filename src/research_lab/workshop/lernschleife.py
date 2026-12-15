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

Der Verlauf (``reports/lernschleife_verlauf.jsonl``, eine Zeile je Tag) liefert "neu seit gestern" und das Tempo.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

VERSION = "lernschleife-tag/1"
HISTORY = "lernschleife_verlauf.jsonl"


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


def collect(root: Path) -> list[dict[str, Any]]:
    """All variant shadows under ``root/data/journal``; a broken file becomes a visible error line, never a crash."""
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

    def guarded(key: str, make: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return [f for f in make() if f]
        except Exception as exc:  # noqa: BLE001 - sichtbar machen statt still verschwinden
            return [{"key": key, "status": "FEHLER", "fehler": f"{type(exc).__name__}: {exc}"[:160]}]

    def read(module: Any) -> dict[str, Any] | None:
        """Nur lesen: die ``laden()`` der Schatten verschieben eine kaputte Datei nach .bak, das darf der Bericht nie."""
        path = journal / module.DEFAULT_PATH
        if not path.is_file():
            return None
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("schema") != module.SCHEMA:
            raise ValueError(f"{path.name}: kein {module.SCHEMA}")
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
    return {"version": VERSION, "tag": today.isoformat(), "at": now.isoformat(), "varianten": rows,
            "vorschlaege": [r["vorschlag"] for r in rows if r.get("vorschlag")],
            "neu_gesamt": sum(r.get("neu") or 0 for r in rows), "aendert_tim": False}


def history_row(report: Mapping[str, Any]) -> dict[str, Any]:
    return {"tag": report["tag"], "n": {r["key"]: r["n"] for r in report["varianten"] if "n" in r}}


STATUS = {"SAMMELT": "sammelt", "URTEIL_FAELLIG": "Urteil fällig", "URTEIL_DA": "Urteil da", "BEENDET": "beendet",
          "FEHLER": "Fehler"}


SHOWS_NUMBERS = ("URTEIL_FAELLIG", "URTEIL_DA", "BEENDET")


def render(report: Mapping[str, Any]) -> str:
    """Kurzer deutscher Text fürs Handy: Ergebnis, Problem, nächster Schritt."""
    rows = report["varianten"]
    lines = [f"# TIM lernt: Morgenbericht {report['tag']}", ""]
    if report["vorschlaege"]:
        lines += ["**Ergebnis:** Es gibt einen Vorschlag.", *[f"- {v}" for v in report["vorschlaege"]], ""]
    else:
        due = [r for r in rows if r.get("status") == "URTEIL_FAELLIG"]
        lines.append("**Ergebnis:** Kein Vorschlag. " + (f"{len(due)} Variante(n) haben genug Fälle, das Urteil wird geprüft."
                                                          if due else "Alle Varianten sammeln noch Fälle."))
        lines.append("")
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


def push_text(report: Mapping[str, Any]) -> tuple[str, str]:
    """(Titel, Text) für die Handy-Meldung."""
    rows = [r for r in report["varianten"] if "n" in r]
    if report["vorschlaege"]:
        return "TIM lernt: Vorschlag", " ".join(report["vorschlaege"])[:400]
    due = sum(1 for r in rows if r["status"] == "URTEIL_FAELLIG")
    return ("TIM lernt: Morgenbericht",
            f"{len(rows)} Varianten laufen, {report['neu_gesamt']} neue Fälle seit gestern. "
            + (f"{due} mit genug Fällen, Urteil wird geprüft." if due else "Kein Vorschlag, alle sammeln noch."))
