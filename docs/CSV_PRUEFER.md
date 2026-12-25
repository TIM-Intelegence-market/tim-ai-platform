# CSV-Prüfer: Kerzen und Handelsjournal

Zwei Werkzeuge für CSV-Dateien von außen (Stand 25.12.2026). Beide lesen nur, ohne Netz und ohne Datenbank. Für Daten in
TIMs Datenbank gilt weiter [DATA_QUALITY.md](DATA_QUALITY.md), für TIMs eigene Pläne `src/research_lab/journal_review.py`.
Entstanden in einem Nachtlauf mit Gratis-Modellen, danach nachgerechnet und angepasst.

## Kerzen prüfen

```bash
python -m src.quality.candle_csv datei.csv --interval 1h
```

Findet fehlende Kerzen, doppelte oder falsch sortierte Zeiten, Zeiten neben dem Raster, unmögliche Hoch/Tief-Werte,
leere oder ungültige Zahlen. Pflichtspalten: Zeit, Open, High, Low, Close, Volume; Binance-Dateien ohne Kopfzeile gehen auch.
Uhrzeiten brauchen eine Zeitzone (`Z`, Versatz oder Unix-Zeit); ein reines Datum gilt als 00:00 UTC.
Monatskerzen: Raster und Lücken werden nicht geprüft. Ohne `--interval` gilt der häufigste Abstand; bei
Dateien mit vielen Lücken das Intervall immer angeben. Lücken vor der ersten und nach der letzten Kerze sieht das
Werkzeug nicht. `--format json` für Skripte. Rückgabe: 0 sauber, 1 Befunde, 2 Datei nicht lesbar.

## Journal auswerten

```bash
python -m src.research_lab.papier_journal_csv journal.csv --gebuehr 0.06 --slippage 0.02
```

Spalten: `Datum, Symbol, Richtung, Einstieg, Stop, Ziel, Ausstieg`. Gebühr und Slippage sind Prozent **je Seite**; die Werte
oben sind nur ein Beispiel, die eigenen eintragen (Standard 0, dann steht ein Hinweis im Bericht). Ergebnis in R vor und
nach Kosten, Trefferquote, größter Rückgang und ein 95-%-Band für den Mittelwert. Verluste über den Stop hinaus zählen voll.
Unter 30 Trades gibt es kein Urteil, nur die Zahlen.

Grenzen: ein Einstieg und ein Ausstieg je Zeile (keine Teilverkäufe), keine Funding-Kosten, die Trades gelten als unabhängig.
Ein Band über null ist ein Hinweis, kein bewiesener Vorteil; für Studien gilt `docs/research_lab/PROTOKOLL.md`.
