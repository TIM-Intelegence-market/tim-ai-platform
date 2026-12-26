# S47 live – Vorwärts-Papierlauf Sniper-Einstiege mit aktiver Verbesserung (1.1)

Uzi hat am 07.12.2026 geschrieben: „danach live test mit aktiver verbesserung“. Das folgt auf S47 und S47b. Dort hat
kein Setup bestanden, aber A und C waren klar besser als die Basis. Code: `src/research_lab/studies/s47_live.py`.
Dieser Plan wurde eingefroren, bevor ein Live-Signal vorlag.

## Was läuft

- **Daten:** Binance-USD-M BTCUSDT-Perp, öffentliche aggTrades nach Id, lückenlos solange die Ids weiterlaufen. Das
  Format ist dasselbe wie bei den S42-Footprint-Tagen. Kein Schlüssel, kein Konto, keine Order. Ort: PS5.
- **Regeln:** S47b 1.0 unverändert, also Range, Bruchregel mit Rückkehr, Setups A, B, C und Basis, Stops, Ziele und
  Kosten. Die Range-Prüfung läuft alle 5 Minuten auf jeder neu geschlossenen 5-m-Kerze.
- **Je Signal drei Varianten, vor dem Start festgelegt:**
  - `HAUPT`: S47b-Regel, Taker. **Nur diese zählt für das Urteil.**
  - `V1_NAH` (ab 1.1, siehe Änderung unten): Limit-Einstieg (Maker). In S47b haben die Gebühren den Vorteil
    aufgefressen.
  - `V2_WEIT`: Mindest-Stop 0,4 % statt 0,2 %. So sind die Gebühren ein kleinerer Teil eines Risikos.
- **Je Setup und Variante höchstens eine Papierposition.** Ein neues Signal zählt erst, wenn das letzte abgerechnet
  ist. Das Abrechnen läuft im selben 5-Minuten-Schritt vor dem Suchen.
- **Protokoll:** Jede Zeile (Signal, Ergebnis) ist mit der vorigen verkettet. Nachträglich ändert sich nichts.

## Aktive Verbesserung (Regeln)

- Varianten ändern nie die Hauptregel von selbst. Der Wochenbericht zeigt je Setup HAUPT gegen V1 und V2.
- Ist eine Variante nach mindestens 30 Trades je Seite besser, schlägt TIM vor, sie zu übernehmen. Übernommen wird sie
  nur auf Uzis Wort und als **neue Zählung** (eigene Version, Zähler auf 0). Neue Varianten (höchstens 2 gleichzeitig)
  werden vorab festgelegt, bevor sie laufen.

## Urteil und Abbruch (nur HAUPT, je Setup)

- **Urteil nach 150 Trades:**
  - Netto ≥ +0,15 R je Trade und untere 95-%-Grenze > 0.
  - Mehr als die Basis im selben Zeitraum.
  - Profit-Faktor ≥ 1,3.
- **Abbruch nach 75 Trades:** Netto < −0,2 R und obere 95-%-Grenze < 0 bedeutet Setup verworfen. Gemeldet wird das im
  Wochenbericht.
- **Seit 26.12.2026 stoppt der Abbruch von selbst** (Schwellen unverändert): Ein verworfenes Setup bekommt eine Zeile
  `abbruch` im Protokoll und danach keine neuen Signale mehr, auch nicht in den Varianten. Offene Papier-Trades werden
  noch abgerechnet. Die Basis ist der Vergleichsmaßstab und läuft, solange noch eines von A, B, C läuft.
- **Notbremse:** Liegt der Sammler mehr als 10 Minuten zurück, gibt es keine neuen Signale. Was in der Pause passiert ist, wird auch später nicht nachträglich bewertet. Id-Lücken stehen im
  Sammlerstand.

## Grenzen

- Funding wird live nicht gezählt. Die Haltezeit liegt bei höchstens 4 h, also höchstens ein Funding-Zeitpunkt.
- Die Maker-Füllung ist weiter das Minuten-Modell aus S47. Die echte Warteschlange aus dem Orderbuch kommt erst in
  einer späteren Version.
- Nachlegen und versteckte Orders bei B sind noch nicht drin. Das ist eine eigene spätere Variante mit dem
  Orderbuch-Recorder.
- Echtgeld bleibt gesperrt. Holdout 2025 wird nie gelesen, denn der Code nimmt nur Tage ab 01.12.2026 aus der eigenen
  Aufnahme.

## Bedienung (PS5)

- **Start:** `python -m src.research_lab.studies.s47_live run --dir ~/tim-research/sniper-live`, gestartet per Cron-Wächter.
- **Stopp:** Datei `STOP` im Ordner.
- **Bericht:** `python -m src.research_lab.studies.s47_live report --dir …`


## Änderung 1.1 (14.12.2026): Limit-Variante neu als `V1_NAH`

- **Befund Woche 1:** `V1_LIMIT` (1.0) hat nie gefüllt, 0 Trades bei 46 Signalen (Basis 38 × verpasst). Der Limitpreis
  lag am Range-Rand (bei A an der Rand-Linie) und galt nur 60 Sekunden. Der Preis war beim Signal aber meist schon
  vom Rand weg. Das ist ein Aufbaufehler der Variante, kein Programmierfehler.
- **Neu `V1_NAH`:** Das Limit liegt einen Tick auf der passiven Seite des letzten Minutenschlusses vor dem Signal (Kauf
  darunter, Verkauf darüber) und gilt 5 Minuten. Ist es beim Start schon ausführbar, zählt das Signal nicht (kein
  Maker möglich). Stop, Ziele und Kosten wie bei HAUPT, Maker-Gebühr beim Einstieg.
- **Unverändert:** `HAUPT` (zählt allein für das Urteil) und `V2_WEIT`. Die eingefrorenen Studien S47 und S47b
  rechnen wie bisher mit 1 Minute (`maker_wait` hat dort den alten Wert).
- Alte `V1_LIMIT`-Zeilen bleiben im verketteten Protokoll, zählen aber im Bericht nicht mehr. `V1_NAH` zählt ab
  dem ersten Signal nach dem Aufspielen von 1.1 neu.
