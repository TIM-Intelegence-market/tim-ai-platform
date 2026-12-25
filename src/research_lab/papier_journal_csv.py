#!/usr/bin/env python3
"""Papier-Journal-Auswertung, Version 2.

Bewertet ein CSV-Handelsjournal (Datum, Symbol, Richtung, Einstieg, Stop, Ziel,
Ausstieg) in R – brutto und nach Gebühr und Slippage – und gibt Anzahl, Summe,
Mittel, Trefferquote, größten Rückgang und ein geseedetes 95-%-Bootstrap-Band
für den Mittelwert aus. Nur Standardbibliothek, siehe docs/CSV_PRUEFER.md.
"""

import argparse
import csv
import decimal
import io
import math
import os
import random
import re
import statistics
import sys
from decimal import Decimal, ROUND_HALF_UP

SPALTEN = ("Datum", "Symbol", "Richtung", "Einstieg", "Stop", "Ziel", "Ausstieg")
PREIS_SPALTEN = ("Einstieg", "Stop", "Ziel", "Ausstieg")
RICHTUNGEN = ("LONG", "SHORT")
TRENNER = (",", ";", "\t")
ZAHL = re.compile(r"^(?:\d+|\d*\.\d+)$")
DEZIMALKOMMA = re.compile(r"^\d+,\d+$")
KLEINE_STICHPROBE = 30
MIN_WIEDERHOLUNGEN = 100
SCHWELLE_HINWEIS = 20000000

HINWEIS_KOSTENLOS = "Hinweis: Gebühr und Slippage sind 0 – Netto entspricht Brutto."
HINWEIS_KODIERUNG = "Hinweis: Datei ist nicht UTF-8 – lese sie als Windows-1252."
KEIN_BAND = "Kein Band: ohne Trades keine Aussage."
GEDANK = "–"


class Lesefehler(Exception):
    pass


class Trade(object):
    __slots__ = ("zeile", "datum", "symbol", "richtung", "preise", "texte")

    def __init__(self, zeile, datum, symbol, richtung, preise, texte):
        self.zeile = zeile
        self.datum = datum
        self.symbol = symbol
        self.richtung = richtung
        self.preise = preise
        self.texte = texte

    def __repr__(self):
        return "Trade(Zeile {}, {} {} {})".format(
            self.zeile, self.richtung, self.symbol, self.texte)


def parse_number(text):
    if not ZAHL.match(text):
        if DEZIMALKOMMA.match(text):
            raise ValueError(
                "'{}' – Dezimalkomma? Bitte Punkt schreiben (z. B. 100.5)".format(text))
        raise ValueError(
            "'{}' ist keine Zahl (Punkt als Dezimalzeichen, z. B. 100.5)".format(text))
    wert = float(text)
    if not math.isfinite(wert) or not wert > 0:
        raise ValueError("{} muss größer als 0 sein".format(text))
    return wert


def ist_leer(row):
    return not row or (len(row) == 1 and not row[0].strip())


def detect_delimiter(kopfzeile):
    bester, beste_anzahl = TRENNER[0], -1
    for kandidat in TRENNER:
        try:
            anzahl = len(next(csv.reader([kopfzeile], delimiter=kandidat)))
        except (StopIteration, csv.Error):
            anzahl = 0
        if anzahl > beste_anzahl:
            bester, beste_anzahl = kandidat, anzahl
    return bester


def pruefe_kopfzeile(kopf):
    klein = [name.lower() for name in kopf]
    erforderlich = [name.lower() for name in SPALTEN]
    if any(name not in klein for name in erforderlich):
        return ("Fehler: Kopfzeile unvollständig. Erwartete Spalten: {}. Gefunden: {}"
                .format(", ".join(SPALTEN), ", ".join(kopf)))
    gesehen = {}
    for name in kopf:
        k = name.lower()
        if k in erforderlich:
            if k in gesehen:
                return ("Fehler: Spalte '{}' kommt in der Kopfzeile doppelt vor."
                        .format(gesehen[k]))
            gesehen[k] = name
    return None


def parse_row(zeile, row, index):
    werte = dict((spalte, row[index[spalte.lower()]].strip()) for spalte in SPALTEN)
    for spalte in SPALTEN:
        if not werte[spalte]:
            return None, "Zeile {}: {} fehlt (leer)".format(zeile, spalte)
    richtung = werte["Richtung"].upper()
    if richtung not in RICHTUNGEN:
        return None, ("Zeile {}: Richtung '{}' ist unbekannt (erwartet: LONG oder SHORT)"
                      .format(zeile, werte["Richtung"]))
    preise, texte = {}, {}
    for spalte in PREIS_SPALTEN:
        texte[spalte] = werte[spalte]
        try:
            preise[spalte] = parse_number(werte[spalte])
        except ValueError as e:
            return None, "Zeile {}: {} {}".format(zeile, spalte, e)
    einstieg, stop = preise["Einstieg"], preise["Stop"]
    if einstieg == stop:
        return None, ("Zeile {}: Risiko 0 – Stop gleich Einstieg ({} {} / Stop {})"
                      .format(zeile, richtung, format_preis(texte["Einstieg"]),
                              format_preis(texte["Stop"])))
    if (richtung == "LONG" and not stop < einstieg) or \
            (richtung == "SHORT" and not stop > einstieg):
        lage = "unter" if richtung == "LONG" else "über"
        return None, ("Zeile {}: Stop auf falscher Seite – bei {} muss der Stop {} dem "
                      "Einstieg liegen (Einstieg {} / Stop {})"
                      .format(zeile, richtung, lage, format_preis(texte["Einstieg"]),
                              format_preis(texte["Stop"])))
    trade = Trade(zeile, werte["Datum"], werte["Symbol"], richtung, preise, texte)
    return trade, None


def parse_journal(lines):
    zeilen = list(lines)
    kopfzeile = None
    for zeile in zeilen:
        if zeile.strip():
            kopfzeile = zeile
            break
    if kopfzeile is None:
        return [], [], None
    leser = csv.reader(zeilen, delimiter=detect_delimiter(kopfzeile))
    kopf, index = None, {}
    trades, fehler = [], []
    for row in leser:
        if ist_leer(row):
            continue
        if kopf is None:
            kopf = [feld.strip() for feld in row]
            fatal = pruefe_kopfzeile(kopf)
            if fatal:
                return [], [], fatal
            index = dict((name.lower(), i) for i, name in enumerate(kopf))
            continue
        zeile = leser.line_num
        if len(row) != len(kopf):
            fehler.append("Zeile {}: {} Felder statt {}".format(zeile, len(row), len(kopf)))
            continue
        trade, grund = parse_row(zeile, row, index)
        if grund:
            fehler.append(grund)
        else:
            trades.append(trade)
    return trades, fehler, None


def evaluate(trade, gebuehr, slippage):
    richtung = 1.0 if trade.richtung == "LONG" else -1.0
    einstieg, stop, ausstieg = (trade.preise["Einstieg"], trade.preise["Stop"],
                                trade.preise["Ausstieg"])
    risiko = abs(einstieg - stop)
    ergebnis = richtung * (ausstieg - einstieg)
    satz = (gebuehr + slippage) / 100.0
    kosten = satz * einstieg + satz * ausstieg
    return (ergebnis / risiko) + 0.0, ((ergebnis - kosten) / risiko) + 0.0


def max_drawdown(rs):
    hoehepunkt, groesster, kumuliert = 0.0, 0.0, 0.0
    for r in rs:
        kumuliert += r
        hoehepunkt = max(hoehepunkt, kumuliert)
        groesster = max(groesster, hoehepunkt - kumuliert)
    return groesster


def summarize(rs):
    anzahl = len(rs)
    if anzahl == 0:
        return {"anzahl": 0, "summe": None, "mittel": None, "treffer": None,
                "trefferquote": None, "rueckgang": None}
    summe = math.fsum(rs)
    treffer = sum(1 for r in rs if r > 0)
    return {"anzahl": anzahl, "summe": summe, "mittel": summe / anzahl,
            "treffer": treffer, "trefferquote": 100.0 * treffer / anzahl,
            "rueckgang": max_drawdown(rs)}


def quantile_band(werte):
    schnitt = statistics.quantiles(werte, n=40, method="exclusive")
    return schnitt[0], schnitt[38]


def bootstrap_band(brutto, netto, seed, wiederholungen):
    n = len(brutto)
    rng = random.Random(seed)
    zufall, nimm_brutto, nimm_netto = rng.random, brutto.__getitem__, netto.__getitem__
    mittel_brutto, mittel_netto = [], []
    for _ in range(wiederholungen):
        idx = [int(zufall() * n) for _ in range(n)]
        mittel_brutto.append(math.fsum(map(nimm_brutto, idx)) / n)
        mittel_netto.append(math.fsum(map(nimm_netto, idx)) / n)
    return quantile_band(mittel_brutto), quantile_band(mittel_netto)


def gerundet(x, stellen):
    with decimal.localcontext() as ctx:
        ctx.prec = 400
        return Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-stellen),
                                                rounding=ROUND_HALF_UP)


def format_zahl(x, stellen, vorzeichen=False):
    d = gerundet(x, stellen)
    ist_null = d.is_zero()
    if ist_null:
        d = d.copy_abs()
    text = format(d, "f")
    if vorzeichen and not ist_null and not text.startswith("-"):
        text = "+" + text
    return text.replace(".", ",")


def format_r(x):
    return format_zahl(x, 2, vorzeichen=True)


def format_prozent(x):
    return format_zahl(x, 1) + " %"


def format_band(band):
    return "[{}; {}]".format(format_zahl(band[0], 3, vorzeichen=True),
                             format_zahl(band[1], 3, vorzeichen=True))


def format_preis(text):
    return text.replace(".", ",")


def format_option(x):
    return format(Decimal(repr(float(x))).normalize(), "f").replace(".", ",") + " %"


def fazit(band, anzahl):
    text = format_band(band)
    lo, hi = gerundet(band[0], 3), gerundet(band[1], 3)
    if anzahl < KLEINE_STICHPROBE:
        return ("Fazit: Zu wenige Trades für ein Urteil ({} von mindestens {}). 95 %-Band für den "
                "Mittelwert netto: {} R.".format(anzahl, KLEINE_STICHPROBE, text))
    anfang = "Fazit: Das 95 %-Band für den Mittelwert netto {} R".format(text)
    if lo <= 0 <= hi:
        return anfang + " schließt die Null ein: kein Vorteil belegt."
    if lo > 0:
        return anfang + " liegt vollständig über der Null: Hinweis auf einen Vorteil, kein Beweis ({} Trades).".format(anzahl)
    return anfang + " liegt vollständig unter der Null: Nachteil belegt ({} Trades).".format(anzahl)


def handels_tabelle(bewertet):
    titel = ("Nr", "Zeile", "Datum", "Symbol", "Richtung", "Einstieg", "Stop", "Ziel",
             "Ausstieg", "R brutto", "R netto")
    rechts = (True, True, False, False, False, True, True, True, True, True, True)
    zellen = []
    for nr, (trade, r_brutto, r_netto) in enumerate(bewertet, 1):
        t = trade.texte
        zellen.append([str(nr), str(trade.zeile), trade.datum, trade.symbol, trade.richtung,
                       format_preis(t["Einstieg"]), format_preis(t["Stop"]),
                       format_preis(t["Ziel"]), format_preis(t["Ausstieg"]),
                       format_r(r_brutto), format_r(r_netto)])
    breiten = [max([len(titel[i])] + [len(z[i]) for z in zellen]) for i in range(len(titel))]
    ausgabe = []
    for zeile in [list(titel)] + zellen:
        zelle = []
        for i, wert in enumerate(zeile):
            zelle.append(wert.rjust(breiten[i]) if rechts[i] else wert.ljust(breiten[i]))
        ausgabe.append(" " + "  ".join(zelle).rstrip())
    return ausgabe


def zusammenfassungs_zeile(label, brutto, netto):
    return "{:<25}{}{}".format(label, str(brutto).rjust(17), str(netto).rjust(17)).rstrip()


def render_report(pfad, gebuehr, slippage, seed, wiederholungen, bewertet, fehler,
                  zeilen_vorhanden):
    zeilen = ["Papier-Journal-Auswertung, Version 2"]
    parameter = (
        ("Datei:", pfad),
        ("Gebühr je Seite:", format_option(gebuehr)),
        ("Slippage je Seite:", format_option(slippage)),
        ("Seed:", str(seed)),
        ("Bootstrap-Wiederholungen:", str(wiederholungen)),
        ("Reihenfolge:", "wie in der Datei (der Rückgang hängt von der Reihenfolge ab)"),
    )
    for name, wert in parameter:
        zeilen.append("{:<27}{}".format(name, wert))
    if gebuehr == 0 and slippage == 0:
        zeilen.append(HINWEIS_KOSTENLOS)
    zeilen.append("")

    if fehler:
        zeilen.append("Fehlerhafte Zeilen (nicht bewertet): {}".format(len(fehler)))
        zeilen.extend("  " + grund for grund in fehler)
        zeilen.append("")

    if not zeilen_vorhanden:
        zeilen.extend(["Keine Trades in der Datei.", ""])
    elif not bewertet:
        zeilen.extend(["Keine gültigen Trades.", ""])
    else:
        zeilen.append("Trades:")
        zeilen.extend(handels_tabelle(bewertet))
        zeilen.append("")

    r_brutto = [b[1] for b in bewertet]
    r_netto = [b[2] for b in bewertet]
    zb, zn = summarize(r_brutto), summarize(r_netto)
    band_brutto = band_netto = None
    if bewertet:
        band_brutto, band_netto = bootstrap_band(r_brutto, r_netto, seed, wiederholungen)

    zeilen.extend(["Zusammenfassung (in R):", "",
                   zusammenfassungs_zeile("", "Brutto", "Netto"),
                   zusammenfassungs_zeile("Anzahl Trades:", zb["anzahl"], "")])
    if bewertet:
        zeilen.extend([
            zusammenfassungs_zeile("Summe:", format_r(zb["summe"]), format_r(zn["summe"])),
            zusammenfassungs_zeile("Mittel:", format_r(zb["mittel"]), format_r(zn["mittel"])),
            zusammenfassungs_zeile("Treffer (R > 0):",
                                   "{} von {}".format(zb["treffer"], zb["anzahl"]),
                                   "{} von {}".format(zn["treffer"], zn["anzahl"])),
            zusammenfassungs_zeile("Trefferquote:", format_prozent(zb["trefferquote"]),
                                   format_prozent(zn["trefferquote"])),
            zusammenfassungs_zeile("Größter Rückgang:", format_zahl(zb["rueckgang"], 2),
                                   format_zahl(zn["rueckgang"], 2)),
            zusammenfassungs_zeile("95 %-Band (Mittel):", format_band(band_brutto),
                                   format_band(band_netto)),
            "",
            fazit(band_netto, zb["anzahl"]),
        ])
        if fehler:
            zeilen.append("Achtung: {} fehlerhafte Zeile(n) fehlen in diesem Ergebnis – erst berichtigen, dann "
                          "neu auswerten.".format(len(fehler)))
        if zb["anzahl"] < KLEINE_STICHPROBE:
            zeilen.append("Achtung: Bei wenigen Trades (hier {}) fällt das Band "
                          "erfahrungsgemäß zu schmal aus – die Aussage ist mit Vorsicht "
                          "zu genießen.".format(zb["anzahl"]))
    else:
        for label in ("Summe:", "Mittel:", "Treffer (R > 0):", "Trefferquote:",
                      "Größter Rückgang:", "95 %-Band (Mittel):"):
            zeilen.append(zusammenfassungs_zeile(label, GEDANK, GEDANK))
        zeilen.extend(["", KEIN_BAND])
    return "\n".join(zeilen) + "\n"


def lese_datei(pfad):
    with open(pfad, "rb") as f:
        daten = f.read()
    try:
        return daten.decode("utf-8-sig").lstrip("\ufeff"), None
    except UnicodeDecodeError:
        pass
    try:
        text = daten.decode("cp1252")
    except UnicodeDecodeError as e:
        raise Lesefehler("Fehler: Datei nicht lesbar: '{}' ({})".format(pfad, e.reason))
    bom = b"\xef\xbb\xbf".decode("cp1252")
    if text.startswith(bom):
        text = text[len(bom):]
    return text, HINWEIS_KODIERUNG


def prozent(text):
    try:
        wert = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("'{}' ist keine Zahl".format(text))
    if not math.isfinite(wert) or wert < 0:
        raise argparse.ArgumentTypeError(
            "'{}' muss eine endliche Zahl >= 0 sein".format(text))
    return wert


def ganze_zahl(text):
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("'{}' ist keine ganze Zahl".format(text))


def wiederholungen(text):
    n = ganze_zahl(text)
    if n < MIN_WIEDERHOLUNGEN:
        raise argparse.ArgumentTypeError(
            "mindestens {} (statt {})".format(MIN_WIEDERHOLUNGEN, text))
    return n


def argumente(argv):
    parser = argparse.ArgumentParser(
        prog="python -m src.research_lab.papier_journal_csv",
        description="Papier-Journal-Auswertung, Version 2: Bewertet ein CSV-Journal in R "
                    "(brutto und nach Gebühr und Slippage) und prüft per Bootstrap, ob das "
                    "95-%-Band für den Mittelwert die Null einschließt.")
    parser.add_argument("datei", help="CSV-Journal mit den Spalten Datum, Symbol, Richtung, "
                        "Einstieg, Stop, Ziel, Ausstieg (Trennzeichen , ; oder Tab)")
    parser.add_argument("--gebuehr", type=prozent, default=0.0, metavar="PROZENT",
                        help="Gebühr je Seite in Prozent des Kurses (Standard: 0)")
    parser.add_argument("--slippage", type=prozent, default=0.0, metavar="PROZENT",
                        help="Slippage je Seite in Prozent des Kurses (Standard: 0)")
    parser.add_argument("--seed", type=ganze_zahl, default=42, metavar="N",
                        help="Seed für das Bootstrap-Band (Standard: 42)")
    parser.add_argument("--bootstrap", type=wiederholungen, default=10000, metavar="N",
                        help="Anzahl der Bootstrap-Wiederholungen, mindestens 100 "
                             "(Standard: 10000)")
    return parser.parse_args(argv)


def main(argv=None):
    args = argumente(sys.argv[1:] if argv is None else argv)
    try:
        text, hinweis = lese_datei(args.datei)
    except FileNotFoundError:
        sys.stderr.write("Fehler: Datei nicht gefunden: '{}'\n".format(args.datei))
        return 1
    except Lesefehler as e:
        sys.stderr.write(str(e) + "\n")
        return 1
    except OSError as e:
        sys.stderr.write("Fehler: Datei nicht lesbar: '{}' ({})\n".format(
            args.datei, e.strerror or str(e)))
        return 1
    if hinweis:
        sys.stderr.write(hinweis + "\n")
    try:
        trades, fehler, fatal = parse_journal(io.StringIO(text, newline=""))
    except csv.Error as e:
        sys.stderr.write("Fehler: Datei nicht lesbar: '{}' ({})\n".format(args.datei, e))
        return 1
    if fatal:
        sys.stderr.write(fatal + "\n")
        return 1
    if len(trades) * args.bootstrap >= SCHWELLE_HINWEIS:
        sys.stderr.write(
            "Hinweis: {} Trades × {} Wiederholungen – das Bootstrap-Band dauert jetzt "
            "länger; für einen schnellen Blick --bootstrap 1000 setzen.\n".format(
                len(trades), args.bootstrap))
    bewertet = [(trade,) + evaluate(trade, args.gebuehr, args.slippage) for trade in trades]
    zeilen_vorhanden = bool(trades) or bool(fehler)
    try:
        sys.stdout.write(render_report(args.datei, args.gebuehr, args.slippage, args.seed,
                                       args.bootstrap, bewertet, fehler, zeilen_vorhanden))
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
