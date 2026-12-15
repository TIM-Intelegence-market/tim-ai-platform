"""Papierkonto des KI-Gehirns: jeder Trade des Modells bekommt einen Zufalls-Zwilling, gezählt wird nach Kosten in R.

Regel ``gehirn/1`` (vor dem Start festgelegt, nichts wird vor 30 geschlossenen Trades nachgestellt):
- Einstieg zum Kurs beim Urteil. Stop und Ziel vom Modell, geprüft in ``urteil.pruefen``.
- ``ZUFALL``: gleicher Moment, gleicher Stop-Abstand, gleicher Ziel-Abstand, Richtung aus dem Hash der Trade-Kennung
  (vom Modell nicht frei wählbar, aber aus Stop und Ziel ableitbar). Er zeigt, was dieselben Abstände ohne Meinung gebracht hätten.
- Verfolgt wird mit 1-Minuten-Kerzen nach dem Einstieg. Treffen Stop und Ziel dieselbe Kerze, zählt der Stop.
  Höchstens ``MAX_STUNDEN``, dann Schluss zum letzten Kurs (``ZEIT``). Fehlen Kerzen zwischen zwei Schritten
  (Dienst stand länger, als das Kerzenfenster reicht), endet das Bein als ``LUECKE`` und zählt in keiner Bilanz.
- Gezählt werden nur Paare, bei denen beide Beine geschlossen sind und keines ``LUECKE`` ist: gleiche Stichprobe.
- Kosten ``KOSTEN_PCT`` je Seite (Gebühr 0,05 % + Slippage 0,02 %), also 0,14 % für Ein- und Ausstieg.
- Höchstens ein offener KI-Trade. Urteil ab ``URTEIL_AB`` geschlossenen KI-Trades: bestanden nur, wenn die Summe über
  0 R liegt und über der des Zufalls. Vorher ist jede Zahl nur ein Zwischenstand.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "tim_gehirn_papier/1"
KOSTEN_PCT = 0.07
MAX_STUNDEN = 72
URTEIL_AB = 30
MAX_FRAGEN = 2000
GRUPPEN = ("KI", "ZUFALL")


def leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "seit": None, "trades": [], "fragen": []}


def laden(pfad: Path | str) -> dict[str, Any]:
    try:
        stand = json.loads(Path(pfad).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return leer()
    if stand.get("schema") != SCHEMA:  # fremde oder kaputte Datei nie überschreiben
        raise ValueError(f"{pfad}: unbekanntes Schema")
    return stand


def speichern(stand: Mapping[str, Any], pfad: Path | str) -> None:
    ziel = Path(pfad)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    neu = ziel.with_suffix(ziel.suffix + ".tmp")
    neu.write_text(json.dumps(stand, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(neu, ziel)


def _bein(gruppe: str, vz: int, kurs: float, risiko: float, gewinn: float) -> dict[str, Any]:
    return {"gruppe": gruppe, "richtung": "LONG" if vz > 0 else "SHORT", "einstieg": kurs, "stop": round(kurs - vz * risiko, 2),
            "ziel": round(kurs + vz * gewinn, 2), "status": "OFFEN", "ende_s": None, "ende_preis": None, "grund": None, "netto_r": None}


def eroeffnen(stand: dict[str, Any], urteil: Mapping[str, Any], kurs: float, zeit_s: float) -> dict[str, Any]:
    """Trade des Modells und Zufalls-Zwilling anlegen. ``urteil`` kommt geprüft aus ``urteil.pruefen`` (LONG/SHORT)."""
    vz = 1 if urteil["richtung"] == "LONG" else -1
    risiko, gewinn = vz * (kurs - urteil["stop"]), vz * (urteil["ziel"] - kurs)
    kennung = hashlib.sha256(f"{round(zeit_s)}|{kurs}|{urteil['stop']}|{urteil['ziel']}".encode()).hexdigest()[:12]
    zufall = 1 if int(hashlib.sha256(f"zufall|{kennung}".encode()).hexdigest(), 16) % 2 else -1
    trade = {"id": kennung, "zeit_s": round(zeit_s), "karte": urteil.get("karte"), "sicherheit": urteil.get("sicherheit"),
             "dafuer": urteil.get("dafuer"), "dagegen": urteil.get("dagegen"), "satz": urteil.get("satz"),
             "beine": [_bein("KI", vz, kurs, risiko, gewinn), _bein("ZUFALL", zufall, kurs, risiko, gewinn)]}
    stand["trades"].append(trade)
    return trade


def _schliessen(bein: dict[str, Any], preis: float, grund: str, zeit_s: float) -> None:
    vz = 1 if bein["richtung"] == "LONG" else -1
    risiko = abs(bein["einstieg"] - bein["stop"])
    kosten = 2 * KOSTEN_PCT / 100 * bein["einstieg"]
    bein.update(status="ZU", ende_s=round(zeit_s), ende_preis=preis, grund=grund,
                netto_r=round((vz * (preis - bein["einstieg"]) - kosten) / risiko, 3))


def folgen(stand: dict[str, Any], kerzen: Sequence[Mapping[str, Any]], jetzt_s: float) -> None:
    """Offene Beine mit 1-Minuten-Kerzen weiterführen. Kerzen: ``time`` (Sekunden, Öffnung), ``high``, ``low``, ``close``."""
    reihe = sorted((k for k in kerzen if k.get("closed")), key=lambda k: k["time"])
    for trade in stand["trades"]:
        frist = trade["zeit_s"] + MAX_STUNDEN * 3600
        for bein in trade["beine"]:
            if bein["status"] != "OFFEN":
                continue
            # die nächste erwartete Kerze muss im Fenster liegen, sonst sind Stop und Ziel in der Lücke unbekannt
            erwartet = bein.get("bis_s") or (trade["zeit_s"] // 60 + 1) * 60
            if reihe and reihe[0]["time"] > erwartet and erwartet < frist:
                bein.update(status="ZU", ende_s=round(jetzt_s), grund="LUECKE", netto_r=None)
                continue
            lang = bein["richtung"] == "LONG"
            letzter = None
            for k in reihe:
                # erst die Kerze, die nach dem Einstieg öffnet: was vor dem Urteil geschah, darf nicht zählen
                if k["time"] < max(trade["zeit_s"], bein.get("bis_s", 0)) or k["time"] >= frist:
                    continue
                hoch, tief = float(k["high"]), float(k["low"])
                bein["bis_s"] = k["time"] + 60
                letzter = float(k["close"])
                if (tief <= bein["stop"]) if lang else (hoch >= bein["stop"]):
                    _schliessen(bein, bein["stop"], "STOP", k["time"] + 60)
                    break
                if (hoch >= bein["ziel"]) if lang else (tief <= bein["ziel"]):
                    _schliessen(bein, bein["ziel"], "ZIEL", k["time"] + 60)
                    break
            if bein["status"] == "OFFEN":
                bein["letzter"] = letzter if letzter is not None else bein.get("letzter")
                if jetzt_s >= frist:
                    _schliessen(bein, bein.get("letzter") or bein["einstieg"], "ZEIT", frist)


def offen(stand: Mapping[str, Any]) -> bool:
    return any(b["gruppe"] == "KI" and b["status"] == "OFFEN" for t in stand["trades"] for b in t["beine"])


def tagebuch(stand: Mapping[str, Any], anzahl: int = 8) -> list[dict[str, Any]]:
    """Die letzten geschlossenen eigenen Trades für die nächste Frage: was gedacht wurde und was daraus wurde."""
    out = []
    for trade in stand["trades"]:
        ki = next(b for b in trade["beine"] if b["gruppe"] == "KI")
        if ki["status"] == "ZU" and ki["netto_r"] is not None:
            out.append({"richtung": ki["richtung"], "karte": trade.get("karte"), "satz": trade.get("satz"),
                        "dafuer": trade.get("dafuer"), "dagegen": trade.get("dagegen"),
                        "ergebnis": ki["grund"], "netto_r": ki["netto_r"]})
    return out[-anzahl:]


def bilanz(stand: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"fragen": len(stand.get("fragen") or []), "offen": int(offen(stand))}
    paare = [t["beine"] for t in stand["trades"] if all(b["status"] == "ZU" and b["netto_r"] is not None for b in t["beine"])]
    out["luecken"] = sum(1 for t in stand["trades"] if any(b["grund"] == "LUECKE" for b in t["beine"]))
    for gruppe in GRUPPEN:
        werte = [b["netto_r"] for beine in paare for b in beine if b["gruppe"] == gruppe]
        out[gruppe] = {"n": len(werte), "summe_r": round(sum(werte), 2), "gewinner": sum(1 for w in werte if w > 0)}
    ki, zufall = out["KI"], out["ZUFALL"]
    out["urteil"] = ("ZU_WENIG_DATEN" if ki["n"] < URTEIL_AB else
                     "BESTANDEN" if ki["summe_r"] > 0 and ki["summe_r"] > zufall["summe_r"] else "NICHT_BESTANDEN")
    return out
