# S55/S56 Bericht: vier Setup-Familien, alle 8 Tests nicht bestanden

Stand 11.12.2026. Regeln: `S55_NACHT_SETUPS_PRAEREGISTRIERUNG.md` (Commit 61b450e) und
`S56_NACHT_SETUPS_1H_PRAEREGISTRIERUNG.md` (Commit e73b0bb), beide vor dem jeweiligen Lauf. Code:
`src/research_lab/studies/s55.py` (nur Standardbibliothek), Tests `tests/test_research_s55.py`.

Daten: Binance USDⓈ-M BTCUSDT 15m 2020–2024, 175.392 Kerzen, keine Lücke. Holdout 2025 nicht geladen.

## Korrektur Kosten (11.12., vor dem Merge)

Die Vorab-Regeln nannten 0,13 % Rundreise als "Protokoll 1.3 Taker". Das Protokoll (`protocol.BASE_COSTS`) sagt
0,05 % Gebühr + 0,03 % Schlupf **je Seite** = 0,16 % Rundreise, +0,05 % bei Stop-Ausgang. Der Code rechnet jetzt
mit 0,16 %; alle Zahlen unten sind die korrigierten. Das Urteil ändert sich nicht (vorher schon alle negativ).

## Urteil

**Alle vier Familien auf beiden Stufen nicht bestanden. Kein Kandidat.** Schon das Training (2020–2023) ist
netto in jedem der 8 Tests negativ; die Validierung 2024 war damit nach Regel nicht mehr entscheidend und wird nur
berichtet. Nichts wurde nachgebessert.

## Zahlen (Ziel 2 R, Protokoll-Kosten, netto R je Trade)

| Familie | Stufe | Training n | Training netto | Training brutto | 2024 n | 2024 netto | 2024 brutto |
|---|---|---|---|---|---|---|---|
| H1 Trend-Rücksetzer | 15m | 130 | −0,44 | +0,09 | 50 | −0,74 | −0,10 |
| H2 nackter POC | 15m | 52 | −0,66 | −0,14 | 11 | −0,41 | +0,09 |
| H3 Fehlausbruch Vortagesrand | 15m | 703 | −0,27 | +0,08 | 187 | −0,28 | +0,11 |
| H4 Ausbruch + Rücktest | 15m | 372 | −0,60 | +0,01 | 107 | −0,65 | +0,15 |
| H1 | 1h | 18 | −0,36 | −0,15 | 6 | −1,21 | −1,00 |
| H2 | 1h | 35 | −0,32 | −0,14 | 7 | −0,35 | −0,14 |
| H3 | 1h | 272 | −0,15 | +0,01 | 69 | −0,21 | −0,03 |
| H4 | 1h | 390 | −0,18 | −0,00 | 87 | −0,16 | +0,03 |

Weitere Lesarten (nur berichtet): Ziele 1,5 R und 3 R, Long/Short getrennt und "ohne Orderflow-Bedingung" sind
ebenfalls netto negativ. Stresskosten: deutlich schlechter (doppelte Gebühr und Schlupf).

## Zufallsvergleich (15m, gleiche Richtungsmischung und gleicher Median-Stop, 20 Läufe)

| Familie | echt brutto | Zufall brutto | Abstand |
|---|---|---|---|
| H1 | +0,03 R | −0,01 ± 0,12 | im Rauschen |
| H3 | +0,08 R (t 1,7) | +0,00 ± 0,04 | etwa 2 Standardabweichungen |
| H4 | +0,04 R | −0,06 ± 0,08 | im Rauschen |

## Was man daraus lernen kann

1. **Die Kosten sind der Hauptgegner.** Auf 15m fressen sie rund 0,35–0,75 R je Trade, weil die natürlichen Stops
   klein sind. Auf 1h (Stop ≥ 1 %) sinken die Kosten auf rund 0,17–0,21 R, aber der Rohvorteil verschwindet mit.
2. **Einzig H3 (Fehlausbruch am Vortagesrand, 15m) zeigt einen kleinen Rohvorteil**, der über dem Zufall liegt
   (+0,08 R brutto, in 4 von 5 Jahren positiv, Long und Short ähnlich). Er reicht netto nicht. Eine Limit-Variante
   (Einstieg am zurückeroberten Rand, Maker) wurde **nachträglich erkundet** (kein Test): netto weiter negativ
   (Training −0,19 R, 2024 −0,45 R, noch mit 0,13 % gerechnet).
3. **Kerzen-Delta ist ein schwacher Orderflow-Ersatz.** Die Orderflow-Bedingung ändert H3 kaum (+0,08 statt
   +0,06 brutto). Was die Kurse (Axia, Price Ladder) als Kern zeigen, Gegenspieler und Absorption je Preisstufe,
   steckt in 15m-Kerzen nicht. Das lässt sich nur vorwärts mit TIMs Perp-Footprint prüfen.
4. Wie S51: Muster an Levels tragen allein (nur Preis) keine Richtung über mehrere Jahre.

## Grenzen

- 15m-Kerzen: Reihenfolge in der Kerze unbekannt, Stop zählt zuerst (vorsichtig).
- POC aus 15m-Kerzen geschätzt, nicht aus Trades.
- Mehrfachtest: S56 ist die zweite Sicht auf dieselben Jahre (Holm über 8); spielte keine Rolle, weil nichts über 0.
- Zweitrechnung: eine unabhängige pandas-Fassung ergab dieselben Zahlen (H4 15m 373 statt 372 Trades).
