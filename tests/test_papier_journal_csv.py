import contextlib
import io
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src.research_lab import papier_journal_csv as pja

ROOT = Path(__file__).resolve().parents[1]
SKRIPT = str(ROOT / "src" / "research_lab" / "papier_journal_csv.py")
BEISPIEL_PFAD = str(ROOT / "tests" / "fixtures" / "papier_journal_csv" / "beispiel.csv")
KOPF = "Datum,Symbol,Richtung,Einstieg,Stop,Ziel,Ausstieg"
BEISPIEL_ZEILEN = (
    "2026-01-05,AAPL,LONG,100,95,110,110",
    "2026-01-07,TSLA,SHORT,50,52,45,46",
    "2026-01-09,EURUSD,LONG,20,19,22,17.5",
    "2026-01-12,AAPL,SHORT,100,103,90,100",
)
HINWEIS = "Hinweis: Gebühr und Slippage sind 0 – Netto entspricht Brutto."
ACHTUNG = "Achtung: Bei wenigen Trades (hier {})"
KEIN_BAND = "Kein Band: ohne Trades keine Aussage."
KEINE_ZAHL = "ist keine Zahl (Punkt als Dezimalzeichen, z. B. 100.5)"
KOSTEN = ("--gebuehr", "0.1", "--slippage", "0.05")

BRUTTO_BEISPIEL = [2.0, 2.0, -2.5, 0.0]
NETTO_BEISPIEL = [1.937, 1.928, -2.55625, -0.1]


def journal(*zeilen, kopf=KOPF, zeilenende="\n"):
    return zeilenende.join((kopf,) + zeilen) + zeilenende


def parse(text):
    return pja.parse_journal(io.StringIO(text, newline=""))


def run_argv(argv, daten=None):
    with tempfile.TemporaryDirectory() as tmp:
        if daten is None:
            return run_pfad(None, argv)
        pfad = os.path.join(tmp, "journal.csv")
        with open(pfad, "wb" if isinstance(daten, bytes) else "w") as f:
            f.write(daten)
        return run_pfad(pfad, argv)


def run_pfad(pfad, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = pja.main(([pfad] if pfad else []) + list(argv))
    return code, out.getvalue(), err.getvalue()


def run(text, *optionen):
    return run_argv(list(optionen), daten=text)


def zeile(out, label):
    treffer = [z for z in out.splitlines() if z.startswith(label)]
    assert len(treffer) == 1, "genau eine Zeile erwartet für {!r}, gefunden: {!r}".format(
        label, treffer)
    return treffer[0].rstrip()


def zellen(out, label):
    return [c.strip() for c in zeile(out, label)[25:].split("  ") if c.strip()]


def baender(out):
    return re.findall(r"\[[^\]]+\]", zeile(out, "95 %-Band (Mittel):"))


def handel(richtung, einstieg, stop, ausstieg, ziel=110, zeile=2):
    texte = {"Einstieg": str(einstieg), "Stop": str(stop), "Ziel": str(ziel),
             "Ausstieg": str(ausstieg)}
    preise = dict((k, float(v)) for k, v in texte.items())
    return pja.Trade(zeile, "2026-01-05", "X", richtung, preise, texte)


def bewerte(text, gebuehr=0.0, slippage=0.0):
    trades, fehler, fatal = parse(text)
    assert not fatal and not fehler, (fehler, fatal)
    return [pja.evaluate(t, gebuehr, slippage) for t in trades]


class TestMath(unittest.TestCase):

    def setUp(self):
        self.text = journal(*BEISPIEL_ZEILEN)

    def test_beispiel_r_brutto_und_netto(self):
        werte = bewerte(self.text, 0.1, 0.05)
        self.assertEqual([b for b, n in werte], BRUTTO_BEISPIEL)
        for (b, n), erwartet in zip(werte, NETTO_BEISPIEL):
            self.assertAlmostEqual(n, erwartet, places=9)

    def test_beispiel_ohne_kosten_netto_gleich_brutto(self):
        for b, n in bewerte(self.text):
            self.assertEqual(b, n)

    def test_beispiel_zusammenfassung_brutto(self):
        z = pja.summarize([b for b, n in bewerte(self.text, 0.1, 0.05)])
        self.assertEqual(z["anzahl"], 4)
        self.assertAlmostEqual(z["summe"], 1.5, places=12)
        self.assertAlmostEqual(z["mittel"], 0.375, places=12)
        self.assertEqual(z["treffer"], 2)
        self.assertAlmostEqual(z["trefferquote"], 50.0, places=12)
        self.assertAlmostEqual(z["rueckgang"], 2.5, places=12)

    def test_beispiel_zusammenfassung_netto(self):
        z = pja.summarize([n for b, n in bewerte(self.text, 0.1, 0.05)])
        self.assertEqual(z["anzahl"], 4)
        self.assertAlmostEqual(z["summe"], 1.20875, places=9)
        self.assertAlmostEqual(z["mittel"], 0.3021875, places=9)
        self.assertEqual(z["treffer"], 2)
        self.assertAlmostEqual(z["trefferquote"], 50.0, places=12)
        self.assertAlmostEqual(z["rueckgang"], 2.65625, places=9)

    def test_kosten_sind_satz_mal_einstieg_plus_ausstieg(self):
        satz = (0.1 + 0.05) / 100
        for einstieg, ausstieg, risiko in ((100, 110, 5), (50, 46, 2), (20, 17.5, 1), (100, 100, 3)):
            b, n = pja.evaluate(handel("LONG", einstieg, einstieg - risiko, ausstieg), 0.1, 0.05)
            self.assertAlmostEqual(b - n, satz * (einstieg + ausstieg) / risiko, places=12)
        b, n = pja.evaluate(handel("LONG", 100, 95, 110), 0.1, 0.05)
        self.assertAlmostEqual((b - n) * 5, 0.315, places=12)
        self.assertAlmostEqual(n, 1.937, places=12)
        b, n = pja.evaluate(handel("SHORT", 50, 52, 46), 0.1, 0.05)
        self.assertAlmostEqual((b - n) * 2, 0.144, places=12)
        self.assertAlmostEqual(n, 1.928, places=12)

    def test_kurssprung_ueber_den_stop_wird_nicht_gekappt(self):
        r = pja.evaluate(handel("SHORT", 100, 103, 110), 0, 0)[0]
        self.assertAlmostEqual(r, -10 / 3, places=12)
        self.assertLess(r, -1)
        self.assertAlmostEqual(pja.evaluate(handel("LONG", 100, 95, 90), 0, 0)[0], -2.0, places=12)
        self.assertAlmostEqual(pja.evaluate(handel("LONG", 100, 95, 95), 0, 0)[0], -1.0, places=12)
        z = pja.summarize([r])
        self.assertAlmostEqual(z["summe"], -10 / 3, places=12)
        self.assertAlmostEqual(z["rueckgang"], 10 / 3, places=12)

    def test_scratch_trade_kein_treffer(self):
        b, n = pja.evaluate(handel("LONG", 100, 95, 100), 0.1, 0)
        self.assertEqual(b, 0.0)
        self.assertEqual(pja.summarize([b])["treffer"], 0)
        self.assertAlmostEqual(n, -(0.001 * 200) / 5, places=12)
        self.assertEqual(pja.summarize([n])["treffer"], 0)

    def test_treffer_weichen_zwischen_brutto_und_netto(self):
        b, n = pja.evaluate(handel("LONG", 100, 99, 100.01), 0.1, 0)
        self.assertAlmostEqual(b, 0.01, places=12)
        self.assertAlmostEqual(n, -0.19001, places=9)
        self.assertEqual(pja.summarize([b])["treffer"], 1)
        self.assertEqual(pja.summarize([n])["treffer"], 0)

    def test_max_drawdown(self):
        self.assertAlmostEqual(pja.max_drawdown([2, 2, -2.5, 0]), 2.5, places=12)
        self.assertAlmostEqual(pja.max_drawdown(NETTO_BEISPIEL), 2.65625, places=9)
        self.assertAlmostEqual(pja.max_drawdown([-1, 2]), 1, places=12)
        self.assertAlmostEqual(pja.max_drawdown([1, 2]), 0, places=12)
        self.assertAlmostEqual(pja.max_drawdown([-1, -1, 0.5]), 2, places=12)
        self.assertAlmostEqual(pja.max_drawdown([1, -0.5, -0.5, 2]), 1, places=12)
        self.assertAlmostEqual(pja.max_drawdown([1, -0.5, -0.5, 2, -1]), 1, places=12)
        self.assertAlmostEqual(pja.max_drawdown([1, -0.5, -0.5, 2, -1, 3, -2]), 2, places=12)
        self.assertEqual(pja.max_drawdown([]), 0)

    def test_kein_negatives_null(self):
        b, n = pja.evaluate(handel("SHORT", 100, 103, 100), 0, 0)
        self.assertEqual(b, 0.0)
        self.assertEqual(math.copysign(1, b), 1)
        self.assertEqual(math.copysign(1, n), 1)

    def test_ziel_in_keiner_formel(self):
        for ziel in ("100", "110", "150"):
            self.assertEqual(pja.evaluate(handel("LONG", 100, 95, 105, ziel=float(ziel)), 0, 0),
                             (1.0, 1.0))


class TestFehlermeldungen(unittest.TestCase):

    def pruefe(self, zeile_csv, meldung, kopf=KOPF):
        trades, fehler, fatal = parse(journal(zeile_csv, kopf=kopf))
        self.assertIsNone(fatal)
        self.assertEqual(trades, [])
        self.assertEqual(fehler, [meldung])

    def test_risiko_null_long(self):
        self.pruefe("2026-01-05,AAPL,LONG,100,100,110,105",
                    "Zeile 2: Risiko 0 – Stop gleich Einstieg (LONG 100 / Stop 100)")

    def test_risiko_null_short(self):
        self.pruefe("2026-01-05,AAPL,SHORT,50.5,50.5,45,46",
                    "Zeile 2: Risiko 0 – Stop gleich Einstieg (SHORT 50,5 / Stop 50,5)")

    def test_stop_falsche_seite_long(self):
        self.pruefe("2026-01-05,AAPL,LONG,100,103,110,105",
                    "Zeile 2: Stop auf falscher Seite – bei LONG muss der Stop unter dem "
                    "Einstieg liegen (Einstieg 100 / Stop 103)")

    def test_stop_falsche_seite_short(self):
        self.pruefe("2026-01-05,AAPL,SHORT,100,97.5,90,95",
                    "Zeile 2: Stop auf falscher Seite – bei SHORT muss der Stop über dem "
                    "Einstieg liegen (Einstieg 100 / Stop 97,5)")

    def test_richtung_unbekannt(self):
        self.pruefe("2026-01-05,AAPL,BUY,100,95,110,105",
                    "Zeile 2: Richtung 'BUY' ist unbekannt (erwartet: LONG oder SHORT)")
        self.pruefe("2026-01-05,AAPL, ,100,95,110,105", "Zeile 2: Richtung fehlt (leer)")

    def test_zu_wenig_felder(self):
        self.pruefe("2026-01-05,AAPL,LONG,100,95,110", "Zeile 2: 6 Felder statt 7")

    def test_zu_viele_felder(self):
        self.pruefe("2026-01-05,AAPL,LONG,100,95,110,105,extra", "Zeile 2: 8 Felder statt 7")

    def test_leeres_feld(self):
        self.pruefe("2026-01-05,,LONG,100,95,110,105", "Zeile 2: Symbol fehlt (leer)")
        self.pruefe(" ,AAPL,LONG,100,95,110,105", "Zeile 2: Datum fehlt (leer)")
        self.pruefe("2026-01-05,AAPL,LONG, ,95,110,105", "Zeile 2: Einstieg fehlt (leer)")
        self.pruefe(" ,AAPL,LONG, , , , ", "Zeile 2: Datum fehlt (leer)")

    def test_dezimalkomma(self):
        semikolon = KOPF.replace(",", ";")
        self.pruefe("2026-01-05;AAPL;LONG;100,5;95;110;105",
                    "Zeile 2: Einstieg '100,5' – Dezimalkomma? Bitte Punkt schreiben (z. B. 100.5)",
                    kopf=semikolon)
        self.pruefe('2026-01-05,AAPL,LONG,"100,5",95,110,105',
                    "Zeile 2: Einstieg '100,5' – Dezimalkomma? Bitte Punkt schreiben (z. B. 100.5)")

    def test_keine_zahl(self):
        for wert in ("abc", "-5", "1e3", "1_000", "nan", "inf", ".", "+100", "100 5"):
            self.pruefe("2026-01-05,AAPL,LONG,{},95,110,105".format(wert),
                        "Zeile 2: Einstieg '{}' {}".format(wert, KEINE_ZAHL))

    def test_null_oder_negativ(self):
        self.pruefe("2026-01-05,AAPL,LONG,0,95,110,105",
                    "Zeile 2: Einstieg 0 muss größer als 0 sein")
        self.pruefe("2026-01-05,AAPL,LONG,100,95,110,0.0",
                    "Zeile 2: Ausstieg 0.0 muss größer als 0 sein")
        self.pruefe("2026-01-05,AAPL,LONG,100,.0,110,105",
                    "Zeile 2: Stop .0 muss größer als 0 sein")
        self.pruefe("2026-01-05,AAPL,LONG,100,95,0,105",
                    "Zeile 2: Ziel 0 muss größer als 0 sein")

    def test_pruefreihenfolge(self):
        self.pruefe("2026-01-05,AAPL,BUY,abc,103,0,105",
                    "Zeile 2: Richtung 'BUY' ist unbekannt (erwartet: LONG oder SHORT)")
        self.pruefe("2026-01-05,AAPL,LONG,abc,103,0,105",
                    "Zeile 2: Einstieg 'abc' " + KEINE_ZAHL)
        self.pruefe("2026-01-05,AAPL,LONG,100,103,0,105",
                    "Zeile 2: Ziel 0 muss größer als 0 sein")
        self.pruefe("2026-01-05,AAPL,LONG,100,103,110,-1",
                    "Zeile 2: Ausstieg '-1' " + KEINE_ZAHL)

    def test_kleinbuchstaben_richtung(self):
        trades, fehler, fatal = parse(journal("2026-01-05,AAPL,long,100,95,110,105",
                                              "2026-01-06,AAPL,Short,50,52,45,46"))
        self.assertEqual((fehler, fatal), ([], None))
        self.assertEqual([t.richtung for t in trades], ["LONG", "SHORT"])
        self.assertEqual([pja.evaluate(t, 0, 0)[0] for t in trades], [1.0, 2.0])

    def test_gueltig_neben_ungueltig(self):
        text = journal("2026-01-05,AAPL,LONG,100,95,110,105",
                       "2026-01-06,AAPL,SHORT,100,97,90,95",
                       "2026-01-07,AAPL,BUY,100,95,110,105",
                       "", "   ",
                       "2026-01-08,AAPL,SHORT,50,52,45,46")
        code, out, err = run(text, "--bootstrap", "100")
        self.assertEqual((code, err), (1, ""))
        self.assertIn("Fehlerhafte Zeilen (nicht bewertet): 2", out)
        self.assertIn("  Zeile 3: Stop auf falscher Seite – bei SHORT muss der Stop über dem "
                      "Einstieg liegen (Einstieg 100 / Stop 97)", out)
        self.assertIn("  Zeile 4: Richtung 'BUY' ist unbekannt (erwartet: LONG oder SHORT)", out)
        self.assertIn("  1      2  2026-01-05  AAPL    LONG", out)
        self.assertIn("  2      7  2026-01-08  AAPL    SHORT", out)
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["2"])
        self.assertEqual(zellen(out, "Summe:"), ["+3,00", "+3,00"])

    def test_raute_ist_kein_kommentar(self):
        self.pruefe("# Kommentar", "Zeile 2: 1 Felder statt 7")


class TestEingabe(unittest.TestCase):

    def test_semikolon(self):
        zeilen = [z.replace(",", ";") for z in BEISPIEL_ZEILEN]
        trades, fehler, fatal = parse(journal(*zeilen, kopf=KOPF.replace(",", ";")))
        self.assertEqual((len(trades), fehler, fatal), (4, [], None))
        self.assertEqual([t.preise["Ausstieg"] for t in trades], [110.0, 46.0, 17.5, 100.0])

    def test_tabulator(self):
        zeilen = [z.replace(",", "\t") for z in BEISPIEL_ZEILEN]
        trades, fehler, fatal = parse(journal(*zeilen, kopf=KOPF.replace(",", "\t")))
        self.assertEqual((len(trades), fehler, fatal), (4, [], None))

    def test_trennzeichen_bevorzugt_komma_bei_gleichstand(self):
        self.assertEqual(pja.detect_delimiter("a;b,c"), ",")
        self.assertEqual(pja.detect_delimiter("a;b;c"), ";")
        self.assertEqual(pja.detect_delimiter("a\tb\tc\t\td"), "\t")

    def test_utf8_bom(self):
        daten = b"\xef\xbb\xbf" + journal(*BEISPIEL_ZEILEN).encode("utf-8")
        code, out, err = run_argv(["--bootstrap", "100"], daten=daten)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["4"])

    def test_doppeltes_utf8_bom(self):
        daten = 2 * b"\xef\xbb\xbf" + journal(*BEISPIEL_ZEILEN).encode("utf-8")
        code, out, err = run_argv(["--bootstrap", "100"], daten=daten)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["4"])

    def test_crlf(self):
        trades, fehler, fatal = parse(journal(*BEISPIEL_ZEILEN, zeilenende="\r\n"))
        self.assertEqual((len(trades), fehler, fatal), (4, [], None))
        self.assertEqual([t.zeile for t in trades], [2, 3, 4, 5])

    def test_symbol_mit_komma_in_anfuehrungszeichen(self):
        trades, fehler, fatal = parse(journal('2026-01-05,"ACME, Inc.",LONG,100,95,110,105'))
        self.assertEqual((fehler, fatal), ([], None))
        self.assertEqual(trades[0].symbol, "ACME, Inc.")

    def test_zusatzspalte_ignoriert(self):
        kopf = KOPF + ",Notiz"
        trades, fehler, fatal = parse(journal("2026-01-05,AAPL,LONG,100,95,110,105,",
                                              "2026-01-06,AAPL,LONG,100,95,110,105,Notiz",
                                              kopf=kopf))
        self.assertEqual((len(trades), fehler, fatal), (2, [], None))

    def test_andere_spaltenreihenfolge(self):
        kopf = "Ausstieg,Ziel,Stop,Einstieg,Richtung,Symbol,Datum"
        trades, fehler, fatal = parse(journal("110,110,95,100,LONG,AAPL,2026-01-05", kopf=kopf))
        self.assertEqual((fehler, fatal), ([], None))
        self.assertEqual(pja.evaluate(trades[0], 0, 0)[0], 2.0)
        self.assertEqual((trades[0].datum, trades[0].symbol), ("2026-01-05", "AAPL"))

    def test_kleinbuchstaben_kopfzeile(self):
        trades, fehler, fatal = parse(journal(*BEISPIEL_ZEILEN, kopf=KOPF.lower()))
        self.assertEqual((len(trades), fehler, fatal), (4, [], None))

    def test_leerzeilen_zwischen_den_zeilen(self):
        trades, fehler, fatal = parse(journal("", *BEISPIEL_ZEILEN[:2], "  ", "\t",
                                              *BEISPIEL_ZEILEN[2:]))
        self.assertEqual((len(trades), fehler, fatal), (4, [], None))
        self.assertEqual([t.zeile for t in trades], [3, 4, 7, 8])

    def test_leere_datei(self):
        for text in ("", "\n", "  \n\n"):
            code, out, err = run(text)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("Keine Trades in der Datei.", out)
            self.assertIn(KEIN_BAND, out)
            self.assertNotIn("Fazit:", out)
            self.assertNotIn("\nTrades:\n", out)
            self.assertEqual(zellen(out, "Anzahl Trades:"), ["0"])
            self.assertEqual(zellen(out, "Summe:"), ["–", "–"])

    def test_nur_kopfzeile(self):
        code, out, err = run(KOPF + "\n")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Keine Trades in der Datei.", out)
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["0"])
        self.assertEqual(zellen(out, "Trefferquote:"), ["–", "–"])
        self.assertEqual(zellen(out, "95 %-Band (Mittel):"), ["–", "–"])
        self.assertEqual(out.count("\n"), run("") [1].count("\n"))

    def test_nur_fehlerhafte_zeilen(self):
        code, out, err = run(journal("2026-01-05,AAPL,BUY,100,95,110,105"), "--bootstrap", "100")
        self.assertEqual((code, err), (1, ""))
        self.assertIn("Keine gültigen Trades.", out)
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["0"])
        self.assertIn(KEIN_BAND, out)
        self.assertNotIn("Fazit:", out)

    def test_datei_fehlt(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfad = os.path.join(tmp, "gibt_es_nicht.csv")
        code, out, err = run_argv([pfad])
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "Fehler: Datei nicht gefunden: '{}'\n".format(pfad))

    def test_verzeichnis(self):
        code, out, err = run_argv([str(ROOT)])
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("Fehler: Datei nicht lesbar: '{}' (".format(ROOT)))

    def test_kopfzeile_unvollstaendig(self):
        code, out, err = run(journal("2026-01-05,AAPL,LONG,100,95,110",
                                     kopf="Datum,Symbol,Richtung,Einstieg,Stop,Ziel"))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "Fehler: Kopfzeile unvollständig. Erwartete Spalten: Datum, Symbol, "
                              "Richtung, Einstieg, Stop, Ziel, Ausstieg. Gefunden: Datum, Symbol, "
                              "Richtung, Einstieg, Stop, Ziel\n")

    def test_spalte_doppelt(self):
        code, out, err = run(journal(*BEISPIEL_ZEILEN, kopf=KOPF + ",symbol"))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "Fehler: Spalte 'Symbol' kommt in der Kopfzeile doppelt vor.\n")

    def test_windows_1252_fallback(self):
        daten = journal("2026-01-05,M\xfcller,LONG,100,95,110,105").encode("cp1252")
        code, out, err = run_argv(["--bootstrap", "100"], daten=daten)
        self.assertEqual((code, err), (0, pja.HINWEIS_KODIERUNG + "\n"))
        self.assertIn("Müller", out)
        code, out, err = run_argv(["--bootstrap", "100"], daten=b"\xef\xbb\xbf" + daten)
        self.assertEqual((code, err), (0, pja.HINWEIS_KODIERUNG + "\n"))
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["1"])

    def test_nicht_lesbar_kodierung(self):
        daten = journal(*BEISPIEL_ZEILEN).encode("utf-8") + b"\x81"
        code, out, err = run_argv([], daten=daten)
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("Fehler: Datei nicht lesbar: '"))

    def test_import_ohne_nebenwirkung(self):
        prozess = subprocess.run([sys.executable, "-c", "import src.research_lab.papier_journal_csv"],
                                 cwd=ROOT, capture_output=True)
        self.assertEqual((prozess.returncode, prozess.stdout, prozess.stderr), (0, b"", b""))


class TestBand(unittest.TestCase):

    WERTE = [1.0, -1.0, 2.0, -0.5, 3.0, -2.0, 0.5, 1.5]

    def test_identische_trades_fallen_zusammen(self):
        self.assertEqual(pja.bootstrap_band([1.0] * 12, [1.0] * 12, 42, 1000),
                         ((1.0, 1.0), (1.0, 1.0)))
        self.assertEqual(pja.bootstrap_band([-2.5], [-2.6], 42, 100),
                         ((-2.5, -2.5), (-2.6, -2.6)))

    def test_gleicher_seed_gleiches_band(self):
        self.assertEqual(pja.bootstrap_band(self.WERTE, self.WERTE, 42, 1000),
                         pja.bootstrap_band(self.WERTE, self.WERTE, 42, 1000))

    def test_anderer_seed_anderes_band(self):
        self.assertNotEqual(pja.bootstrap_band(self.WERTE, self.WERTE, 42, 1000),
                            pja.bootstrap_band(self.WERTE, self.WERTE, 7, 1000))

    def test_untere_groessere_grenze_und_innerhalb_der_spanne(self):
        for band in pja.bootstrap_band(self.WERTE, self.WERTE, 42, 1000):
            self.assertLessEqual(band[0], band[1])
            self.assertGreaterEqual(band[0], min(self.WERTE))
            self.assertLessEqual(band[1], max(self.WERTE))

    def test_brutto_und_netto_teilen_dieselben_resamples(self):
        (blo, bhi), (nlo, nhi) = pja.bootstrap_band(self.WERTE, [v + 1 for v in self.WERTE],
                                                    42, 1000)
        self.assertAlmostEqual(nlo, blo + 1, places=12)
        self.assertAlmostEqual(nhi, bhi + 1, places=12)

    def test_vorteil_belegt(self):
        werte = [1.0] * 29 + [-1.0]
        _, band = pja.bootstrap_band(werte, werte, 42, 10000)
        self.assertGreater(band[0], 0)
        self.assertEqual(pja.fazit(band, 30),
                         "Fazit: Das 95 %-Band für den Mittelwert netto {} R liegt vollständig "
                         "über der Null: Hinweis auf einen Vorteil, kein Beweis (30 Trades).".format(pja.format_band(band)))

    def test_kein_vorteil_belegt(self):
        _, band = pja.bootstrap_band([1.0, -1.0], [1.0, -1.0], 42, 10000)
        self.assertEqual(band, (-1.0, 1.0))
        self.assertEqual(pja.fazit(band, 40),
                         "Fazit: Das 95 %-Band für den Mittelwert netto [-1,000; +1,000] R "
                         "schließt die Null ein: kein Vorteil belegt.")

    def test_nachteil_belegt(self):
        _, band = pja.bootstrap_band([-1.0] * 5, [-1.0] * 5, 42, 10000)
        self.assertEqual(pja.fazit(band, 40),
                         "Fazit: Das 95 %-Band für den Mittelwert netto [-1,000; -1,000] R "
                         "liegt vollständig unter der Null: Nachteil belegt (40 Trades).")

    def test_fazit_nach_dem_gedruckten_band(self):
        self.assertEqual(pja.format_band((0.0004, 0.5)), "[0,000; +0,500]")
        for band in ((0.0004, 0.5), (-0.0004, 0.5), (-0.5, 0.0006), (-0.5, 0.0)):
            self.assertIn("schließt die Null ein", pja.fazit(band, 50), band)
        self.assertIn("über der Null", pja.fazit((0.0006, 0.5), 50))
        self.assertIn("unter der Null", pja.fazit((-0.5, -0.0006), 50))

    def test_warnung_unter_30_trades(self):
        zeilen = ["2026-01-05,AAPL,LONG,100,99,110,101"] * 29
        _, out29, _ = run(journal(*zeilen), "--bootstrap", "100")
        self.assertIn(ACHTUNG.format(29), out29)
        self.assertIn("Zu wenige Trades für ein Urteil (29 von mindestens 30)", out29)
        self.assertNotIn("belegt", out29)
        _, out30, _ = run(journal(*(zeilen + ["2026-01-06,AAPL,LONG,100,99,110,101"])),
                          "--bootstrap", "100")
        self.assertNotIn("Achtung", out30)
        self.assertIn("Hinweis auf einen Vorteil, kein Beweis (30 Trades)", out30)

    def test_netto_band_weicht_erst_mit_kosten_ab(self):
        _, ohne, _ = run(journal(*BEISPIEL_ZEILEN), "--bootstrap", "500")
        _, mit, _ = run(journal(*BEISPIEL_ZEILEN), "--bootstrap", "500", *KOSTEN)
        self.assertEqual(len(set(baender(ohne))), 1)
        self.assertNotEqual(baender(mit)[0], baender(mit)[1])
        self.assertEqual(baender(ohne)[0], baender(mit)[0])

    def test_beispiel_schliesst_die_null_ein(self):
        _, out, _ = run(journal(*BEISPIEL_ZEILEN), *KOSTEN)
        self.assertIn("Zu wenige Trades für ein Urteil (4 von mindestens 30)", out)
        self.assertIn(ACHTUNG.format(4), out)


class TestFormat(unittest.TestCase):

    def test_r_mit_vorzeichen(self):
        self.assertEqual(pja.format_r(2.0), "+2,00")
        self.assertEqual(pja.format_r(-2.5), "-2,50")
        self.assertEqual(pja.format_r(0.375), "+0,38")
        self.assertEqual(pja.format_r(0.125), "+0,13")
        self.assertEqual(pja.format_r(2.65625), "+2,66")
        self.assertEqual(pja.format_r(-1.205), "-1,21")

    def test_nie_negatives_null(self):
        for wert in (0.0, -0.0, -0.001, -0.0049, -1e-12):
            self.assertEqual(pja.format_r(wert), "0,00")
        self.assertEqual(pja.format_band((-0.0004, -0.0)), "[0,000; 0,000]")
        self.assertEqual(pja.format_band((-0.0004, 0.5)), "[0,000; +0,500]")

    def test_prozent(self):
        self.assertEqual(pja.format_prozent(50.0), "50,0 %")
        self.assertEqual(pja.format_prozent(100 / 3), "33,3 %")
        self.assertEqual(pja.format_prozent(0.0), "0,0 %")
        self.assertEqual(pja.format_prozent(66.66666666666667), "66,7 %")

    def test_band_mit_drei_stellen(self):
        self.assertEqual(pja.format_band((-1.375, 2.0)), "[-1,375; +2,000]")
        self.assertEqual(pja.format_band((0.1234567, -0.5)), "[+0,123; -0,500]")
        self.assertEqual(pja.format_band((1.23456, 2.0)), "[+1,235; +2,000]")

    def test_preise_wie_geschrieben(self):
        self.assertEqual(pja.format_preis("17.5"), "17,5")
        self.assertEqual(pja.format_preis("100"), "100")
        self.assertEqual(pja.format_preis(".5"), ",5")
        self.assertEqual(pja.format_preis("100.50"), "100,50")

    def test_optionen(self):
        self.assertEqual(pja.format_option(0.1), "0,1 %")
        self.assertEqual(pja.format_option(0.05), "0,05 %")
        self.assertEqual(pja.format_option(0.0), "0 %")
        self.assertEqual(pja.format_option(100.0), "100 %")

    def test_riesige_zahlen_stuerzen_nicht_ab(self):
        self.assertEqual(pja.format_r(1e300), "+" + "1" + "0" * 300 + ",00")
        self.assertEqual(pja.format_r(1e-300), "0,00")
        self.assertEqual(pja.format_band((1e30, 1e30)), "[+1" + "0" * 30 + ",000; +1" + "0" * 30 + ",000]")
        text = journal("2026-01-05,X,LONG,1{},95,110,1{}".format("0" * 200, "0" * 200),
                       "2026-01-06,X,LONG,100,95,110,105")
        code, out, err = run(text, "--bootstrap", "100")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["2"])

    def test_fazit_nennt_verworfene_zeilen(self):
        _, out, _ = run(journal(*BEISPIEL_ZEILEN, "2026-01-13,X,LONG,100,95,110,abc"), "--bootstrap", "100")
        self.assertIn("Achtung: 1 fehlerhafte Zeile(n) fehlen in diesem Ergebnis", out)

    def test_deutsche_zeichen(self):
        bericht = pja.render_report("x", 0, 0, 42, 100, [], [], False)
        self.assertIn("Größter Rückgang:", bericht)
        self.assertIn("– die Aussage ist mit Vorsicht zu genießen.", pja.render_report(
            "x", 0, 0, 42, 100, [(handel("LONG", 100, 95, 105), 1.0, 1.0)], [], True))
        self.assertIn("schließt die Null ein", pja.fazit((-1, 1), 40))


class TestCli(unittest.TestCase):

    def usage_error(self, argv, meldung):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                pja.main(argv)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn(meldung, err.getvalue())

    def test_gebuehr_negativ(self):
        self.usage_error(["x", "--gebuehr", "-1"], "'-1' muss eine endliche Zahl >= 0 sein")

    def test_gebuehr_nan(self):
        self.usage_error(["x", "--gebuehr", "nan"], "'nan' muss eine endliche Zahl >= 0 sein")
        self.usage_error(["x", "--slippage", "inf"], "'inf' muss eine endliche Zahl >= 0 sein")
        self.usage_error(["x", "--gebuehr", "abc"], "'abc' ist keine Zahl")

    def test_bootstrap_unter_100(self):
        self.usage_error(["x", "--bootstrap", "10"], "mindestens 100")
        self.usage_error(["x", "--bootstrap", "abc"], "'abc' ist keine ganze Zahl")
        self.usage_error(["x", "--seed", "1.5"], "'1.5' ist keine ganze Zahl")

    def test_pfad_fehlt(self):
        self.usage_error([], "datei")

    def test_hilfe_ist_deutsch(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                pja.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("Gebühr je Seite in Prozent des Kurses", out.getvalue())
        self.assertIn("Anzahl der Bootstrap-Wiederholungen, mindestens 100", out.getvalue())

    def test_exitcodes(self):
        self.assertEqual(run(journal(*BEISPIEL_ZEILEN), "--bootstrap", "100")[0], 0)
        self.assertEqual(run(journal(*BEISPIEL_ZEILEN, "2026-01-13,AAPL,BUY,100,95,110,105"),
                             "--bootstrap", "100")[0], 1)

    def test_hinweis_bei_null_kosten(self):
        _, ohne, _ = run(journal(*BEISPIEL_ZEILEN), "--bootstrap", "100")
        _, mit, _ = run(journal(*BEISPIEL_ZEILEN), "--bootstrap", "100", "--gebuehr", "0.1")
        self.assertIn(HINWEIS, ohne)
        self.assertNotIn(HINWEIS, mit)
        self.assertIn("Gebühr je Seite:           0,1 %", mit)
        self.assertIn("Slippage je Seite:         0 %", mit)

    def test_hinweis_bei_vielen_zuegen(self):
        text = journal(*BEISPIEL_ZEILEN)
        self.assertEqual(run(text)[2], "")
        schwelle = pja.SCHWELLE_HINWEIS
        pja.SCHWELLE_HINWEIS = 8
        try:
            _, out, err = run(text)
        finally:
            pja.SCHWELLE_HINWEIS = schwelle
        self.assertEqual(err, "Hinweis: 4 Trades × 10000 Wiederholungen – das Bootstrap-Band "
                              "dauert jetzt länger; für einen schnellen Blick --bootstrap 1000 "
                              "setzen.\n")
        self.assertIn("Fazit:", out)

    def test_geschlossene_rohre(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfad = os.path.join(tmp, "lang.csv")
            with open(pfad, "w", encoding="utf-8") as f:
                f.write(journal(*["2026-01-05,S{},LONG,100,99,110,101".format(i)
                                  for i in range(3000)]))
            prozess = subprocess.Popen([sys.executable, SKRIPT, pfad, "--bootstrap", "100"],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertTrue(prozess.stdout.readline().startswith(b"Papier-Journal"))
            prozess.stdout.close()
            err = prozess.stderr.read()
            self.assertEqual(prozess.wait(), 0, err)
            self.assertNotIn(b"BrokenPipeError", err)
            self.assertNotIn(b"Traceback", err)

    def test_gleicher_seed_gleiche_ausgabe(self):
        ausgaenge = (100.5, 99.5, 101.5, 98.5, 102, 98, 100.2, 101)
        zeilen = ["2026-01-0{},X,LONG,100,99,110,{}".format(i + 1, a)
                  for i, a in enumerate(ausgaenge)]
        with tempfile.TemporaryDirectory() as tmp:
            pfad = os.path.join(tmp, "journal.csv")
            with open(pfad, "w", encoding="utf-8") as f:
                f.write(journal(*zeilen))
            args = ("--seed", "42")
            self.assertEqual(run_pfad(pfad, args), run_pfad(pfad, args))
            _, base, _ = run_pfad(pfad, args)
            _, other, _ = run_pfad(pfad, ("--seed", "1"))
        self.assertNotEqual(zeile(base, "95 %-Band (Mittel):"), zeile(other, "95 %-Band (Mittel):"))

    def test_beispiel_band_ist_unabhaengig_vom_seed(self):
        text = open(BEISPIEL_PFAD, encoding="utf-8").read()
        for seed in ("1", "7", "99"):
            _, out, _ = run_argv(["--seed", seed], daten=text)
            self.assertEqual(baender(out), ["[-1,375; +2,000]", "[-1,375; +2,000]"])

    def test_beispiel_datei_mit_handzahlen(self):
        text = open(BEISPIEL_PFAD, encoding="utf-8").read()
        self.assertEqual(text, journal(*BEISPIEL_ZEILEN))
        code, out, err = run_argv(list(KOSTEN), daten=text)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(zellen(out, "Anzahl Trades:"), ["4"])
        self.assertEqual(zellen(out, "Summe:"), ["+1,50", "+1,21"])
        self.assertEqual(zellen(out, "Mittel:"), ["+0,38", "+0,30"])
        self.assertEqual(zellen(out, "Treffer (R > 0):"), ["2 von 4", "2 von 4"])
        self.assertEqual(zellen(out, "Trefferquote:"), ["50,0 %", "50,0 %"])
        self.assertEqual(zellen(out, "Größter Rückgang:"), ["2,50", "2,66"])
        self.assertIn("  3      4  2026-01-09  EURUSD  LONG            20    19    22      17,5"
                      "     -2,50    -2,56", out)
        self.assertIn("  4      5  2026-01-12  AAPL    SHORT          100   103    90       100"
                      "      0,00    -0,10", out)
        self.assertIn("Zu wenige Trades für ein Urteil (4 von mindestens 30)", out)
        self.assertIn(ACHTUNG.format(4), out)

    def test_beispiel_datei_band_endpunkte_seed_42(self):
        text = open(BEISPIEL_PFAD, encoding="utf-8").read()
        _, ohne, _ = run_argv([], daten=text)
        self.assertEqual(baender(ohne), ["[-1,375; +2,000]", "[-1,375; +2,000]"])
        _, mit, _ = run_argv(list(KOSTEN), daten=text)
        self.assertEqual(baender(mit), ["[-1,375; +2,000]", "[-1,435; +1,933]"])

    def test_subprocess(self):
        prozess = subprocess.run([sys.executable, SKRIPT, "beispiel.csv"], cwd=os.path.dirname(BEISPIEL_PFAD),
                                 capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(prozess.returncode, 0, prozess.stderr)
        self.assertIn("Fazit:", prozess.stdout)
        self.assertEqual(prozess.stderr, "")
        with tempfile.TemporaryDirectory() as tmp:
            pfad = os.path.join(tmp, "falsch.csv")
            with open(pfad, "w", encoding="utf-8") as f:
                f.write(journal(*BEISPIEL_ZEILEN, "2026-01-13,AAPL,BUY,100,95,110,105"))
            prozess = subprocess.run([sys.executable, SKRIPT, pfad], capture_output=True,
                                     text=True, encoding="utf-8")
            self.assertEqual(prozess.returncode, 1, prozess.stderr)
            self.assertIn("Zeile 6: Richtung 'BUY' ist unbekannt", prozess.stdout)
            self.assertEqual(zellen(prozess.stdout, "Anzahl Trades:"), ["4"])


if __name__ == "__main__":
    unittest.main()
