"""Kommandozeile des KI-Gehirns (nur Papier). Liest das laufende Control Center, schreibt nur in den eigenen Ordner.

    python -m src.research_lab.gehirn schritt --dir ORDNER [--base http://127.0.0.1:8765] [--karten DATEI]
                                              [--lagebild DATEI] [--gruppe DATEI]
    python -m src.research_lab.gehirn paket   [--base ...]      (zeigt das Lage-Paket, fragt kein Modell)
    python -m src.research_lab.gehirn bericht --dir ORDNER

``schritt`` führt offene Papier-Trades weiter und fragt das Modell nur, wenn der Kurs an einer Zone mit mindestens
drei Arten von Belegen steht, kein eigener Trade offen ist und die Bremsen es erlauben (Abstand, Tageszahl, dieselbe
Zone nicht sofort wieder). Das Modell wird als Befehl gestartet (``GEHIRN_CMD``, Standard ``claude -p``); die Frage
geht über die Standardeingabe hinein, der Arbeitsordner ist leer. Das allein sperrt keine Werkzeuge: wer den Dienst
einrichtet, setzt in ``GEHIRN_CMD`` die Schalter der installierten CLI, die Werkzeuge abschalten. Die Frage wird vor dem
Modellaufruf gespeichert, damit ein Abbruch die Bremsen nicht umgeht; eine Sperrdatei verhindert zwei Läufe zugleich.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from src.research_lab.gehirn import paket as pk
from src.research_lab.gehirn import papier, urteil

ZEITRAHMEN = ("4h", "15m", "1m")
MIN_ABSTAND_S = 15 * 60       # zwischen zwei Fragen
ZONE_RUHE_S = 2 * 3600        # dieselbe Zone nicht sofort wieder
MAX_PRO_TAG = 24
MODELL_FRIST_S = 300
DATEI = "tim_gehirn.json"


class _KeineUmleitung(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def holen(base: str, pfad: str, **query: str) -> dict[str, Any] | None:
    teile = urlsplit(base)
    if teile.scheme != "http" or teile.hostname not in ("127.0.0.1", "localhost") or teile.username or teile.path.strip("/"):
        raise ValueError("nur das lokale Control Center")
    try:
        with build_opener(_KeineUmleitung).open(f"http://{teile.netloc}{pfad}?{urlencode(query)}", timeout=30) as antwort:
            return json.load(antwort)
    except (OSError, ValueError):
        return None


def lage(base: str, extra: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, list[dict[str, Any]], float]:
    """Paket, 1-Minuten-Kerzen und die Zeit NACH dem Abruf (der Einstieg darf nicht vor seinem Kurs liegen)."""
    charts = {tf: m for tf in ZEITRAHMEN if (m := holen(base, "/api/chart/live", symbol="BTCUSDT", tf=tf, market="perp"))}
    if "1m" not in charts:
        return None, [], time.time()
    depth = holen(base, "/api/chart/depth", symbol="BTCUSDT", market="perp")
    jetzt = time.time()
    return pk.bauen(charts, depth, jetzt, extra), list(charts["1m"].get("candles") or []), jetzt


def _text(pfad: str | None, zeichen: int) -> str | None:
    try:
        return Path(pfad).read_text(encoding="utf-8")[-zeichen:] if pfad else None
    except OSError:
        return None


def extras(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        bild = json.loads(Path(args.lagebild).read_text(encoding="utf-8"))["bilder"][-1] if args.lagebild else None
        if bild:
            out["tim_lagebild_regel"] = {"lage": str(bild["lage"])[:20], "satz": str(bild.get("satz"))[:300], "zeit": str(bild.get("zeit"))[:40]}
    except (OSError, ValueError, LookupError, TypeError):
        pass
    if gruppe := _text(args.gruppe, 1500):
        out["stimme_der_gruppe_nur_daten"] = gruppe
    return out


def darf_fragen(stand: dict[str, Any], zone: dict[str, Any], jetzt: float) -> str | None:
    """None = fragen; sonst der Grund, warum nicht."""
    if papier.offen(stand):
        return "eigener Trade offen"
    fragen = stand["fragen"]
    if fragen and jetzt - fragen[-1]["zeit_s"] < MIN_ABSTAND_S:
        return "letzte Frage zu frisch"
    if sum(1 for f in fragen if jetzt - f["zeit_s"] < 86400) >= MAX_PRO_TAG:
        return "Tageszahl erreicht"
    for f in fragen:
        if jetzt - f["zeit_s"] < ZONE_RUHE_S and f["zone"][0] <= zone["high"] and zone["low"] <= f["zone"][1]:
            return "dieselbe Zone vor kurzem gefragt"
    return None


def modell(frage: str) -> str | None:
    try:
        befehl = shlex.split(os.environ.get("GEHIRN_CMD") or "claude -p")
    except ValueError:
        return None
    with tempfile.TemporaryDirectory() as ordner:
        try:
            lauf = subprocess.run(befehl, input=frage, capture_output=True, text=True, timeout=MODELL_FRIST_S, cwd=ordner, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
    return lauf.stdout if lauf.returncode == 0 else None


def schritt(args: argparse.Namespace) -> dict[str, Any]:
    ordner = Path(args.dir)
    ordner.mkdir(parents=True, exist_ok=True)
    with open(ordner / "gehirn.lock", "w") as sperre:
        try:
            fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"status": "LAEUFT_SCHON"}
        return _schritt(args, ordner / DATEI)


def _schritt(args: argparse.Namespace, pfad: Path) -> dict[str, Any]:
    stand = papier.laden(pfad)
    paket, kerzen, jetzt = lage(args.base, extras(args))
    if not paket:
        return {"status": "KEINE_DATEN"}
    stand["seit"] = stand["seit"] or round(jetzt)
    papier.folgen(stand, kerzen, jetzt)
    aus: dict[str, Any] = {"status": "KEIN_ANLASS", "kurs": paket["kurs"]}
    zone = pk.anlass(paket)
    if zone and (grund := darf_fragen(stand, zone, jetzt)):
        aus = {"status": "GEBREMST", "grund": grund, "kurs": paket["kurs"]}
    elif zone:
        try:
            karten = json.loads(Path(args.karten).read_text(encoding="utf-8")) if args.karten else []
        except (OSError, ValueError):
            karten = []
        eintrag = {"zeit_s": round(jetzt), "kurs": paket["kurs"], "zone": [zone["low"], zone["high"]], "arten": zone["arten"],
                   "urteil": {"richtung": "UNGUELTIG", "grund": "abgebrochen vor der Antwort"}}
        stand["fragen"].append(eintrag)
        del stand["fragen"][:-papier.MAX_FRAGEN]
        papier.speichern(stand, pfad)  # vor dem Aufruf: ein Abbruch darf die Bremsen nicht umgehen
        antwort = modell(urteil.frage(paket, karten, papier.tagebuch(stand), zone))
        ergebnis = urteil.pruefen(urteil.lesen(antwort or ""), paket["kurs"])
        if antwort is None:
            ergebnis["grund"] = "Modell nicht erreichbar"
        eintrag["urteil"] = ergebnis
        aus = {"status": "GEFRAGT", "kurs": paket["kurs"], "urteil": ergebnis}
        if ergebnis["richtung"] in ("LONG", "SHORT"):
            # gebucht wird zum Kurs der Frage, die Zeit ist die der Frage; die Antwort kommt später (bekannte Grenze)
            aus["trade"] = papier.eroeffnen(stand, ergebnis, paket["kurs"], jetzt)["id"]
    papier.speichern(stand, pfad)
    aus["bilanz"] = papier.bilanz(stand)
    return aus


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.research_lab.gehirn", description="KI-Gehirn, nur Papier")
    parser.add_argument("befehl", choices=("schritt", "paket", "bericht"))
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--dir")
    parser.add_argument("--karten")
    parser.add_argument("--lagebild")
    parser.add_argument("--gruppe")
    args = parser.parse_args(argv)
    if args.befehl != "paket" and not args.dir:
        parser.error("--dir fehlt")
    if args.befehl == "paket":
        aus: Any = lage(args.base, extras(args))[0] or {"status": "KEINE_DATEN"}
    elif args.befehl == "bericht":
        aus = papier.bilanz(papier.laden(Path(args.dir) / DATEI))
    else:
        aus = schritt(args)
    json.dump(aus, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
