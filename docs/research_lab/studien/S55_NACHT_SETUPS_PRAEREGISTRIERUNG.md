# S55: Vier Setup-Familien für die verpassten Moves vom 05.–10.12. (Vorab-Regeln)

Stand 11.12.2026 ~02:00 Ortszeit. Auftrag Uzi 11.12. 01:43: "recherchiere und verbessere TIM … am besten schon neue
setups". Diese Regeln stehen fest, **bevor** ein Ergebnis gerechnet wurde (Commit-Zeit = Beleg). Status:
Rückblick Training/Validierung, **Holdout 2025 ist verbraucht (HOLDOUT_LOCK.json) und wird nicht geladen**, kein
Echtgeld, nichts live. Ein Bestehen hier ist nur ein Grund für einen Papier-Schatten mit Vorwärtszählung ab dem
Merge-Tag, kein Handelsvorteil.

## Anlass

- 05.–09.12.: Anstieg ~40,8k → 51,1k. TIM hatte keinen "Rücksetzer im Aufwärtstrend kaufen"-Long; der
  Setup-Pfad lieferte nur Shorts gegen den Trend.
- 09.12. 18:31: nPOC-Short an der 1D-nPOC-Zone 50.995–51.250 nur beobachtet.
- 09.12. 09:00: Ausbruch über die 2-Tage-Decke 48.050–48.150 mit Rücktest (Setup-Akte, Nachanalyse) ohne Regel.
- Kursmaterial (Projektdateien, Axia Footprint Course Unit 07/08/11/12, Price-Ladder-Kurs Modul 9/11):
  Fehlausbruch mit gefangenen Initiativ-Händlern, Rücktest nach Annahme, erster Test eines alten Werts.

## Daten

Binance USDⓈ-M BTCUSDT 15-Minuten-Kerzen 2020-01-01 bis 2024-12-31 (data.binance.vision-Archive, Kopie vom Mac
`worktrees/s4-zaehllauf`, 175.392 Kerzen, keine Lücke). Je Kerze das Taker-Kaufvolumen → Kerzen-Delta
(Kauf − Verkauf) und Käuferanteil `br`. Das ist ein grober Orderflow-Ersatz (keine Preisstufen, kein Orderbuch).
Training 2020–2023, Validierung 2024.

Abgeleitet, jeweils nur aus Abgeschlossenem: Vortag (UTC) Hoch/Tief/Schluss, Tages-Volumenprofil aus 15m-Kerzen
(Volumen gleichmäßig über die Kerzenspanne, Stufe 0,05 % des Tagesöffnungskurses, Value Area 70 %), Tages-EMA20,
4h-Schluss und 4h-EMA50 des letzten abgeschlossenen 4h-Blocks, 15m-EMA200 (≈ 1h-EMA50), 15m-ATR über 96 Kerzen.

Tagestrend auf = Vortagesschluss > Tages-EMA20 und EMA20 steigt; ab = umgekehrt.

## Gemeinsame Trade-Regeln

- Signal am Schluss einer 15m-Kerze, Einstieg zum Eröffnungskurs der nächsten (Taker).
- Stop wie je Familie; Abstand nach Einstieg mindestens 0,1 %, sonst kein Trade.
- Ziel 2 R, Zeitausstieg 48 h (192 Kerzen) zum Schluss. Liegen Stop und Ziel in derselben Kerze, zählt der Stop.
- Je Familie höchstens ein offener Trade.
- Kosten Protokoll 1.3 Taker: 0,13 % Rundreise (Lesefehler, siehe Bericht: Protokoll = 0,16 %, korrigiert vor dem Merge), +0,05 % bei Stop-Ausgang; Funding 0,01 % je 8 h immer gegen die
  Position. Stress = Gebühr/Schlupf doppelt.

## Familien (je eine Hauptregel = ein Test)

**H1 Trend-Rücksetzer mit Käufer-Rückkehr (TRK).** Long: Tagestrend auf, 4h-Schluss > 4h-EMA50, die 8 Kerzen davor
schlossen alle über der 15m-EMA200, die Signalkerze berührt die EMA200 (Tief ≤ EMA200) und schließt darüber, mit
Delta > 0 und `br` ≥ 0,55. Stop = tiefstes Tief der letzten 4 Kerzen − 0,25 ATR. Short spiegelbildlich.

**H2 Erster Test eines nackten Tages-POC (nPOC).** Nackter POC = POC eines der letzten 20 abgeschlossenen Tage, den
der Kurs seit Tagesende nicht mehr gehandelt hat. Short: Kerze handelt erstmals über einen nackten POC oberhalb
(Hoch ≥ POC), schließt darunter, `br` ≤ 0,45. Stop = max(Hoch, POC) + 0,5 ATR. Long spiegelbildlich. Der POC ist
danach verbraucht, auch ohne Trade.

**H3 Fehlausbruch am Vortagesrand mit gefangenen Käufern/Verkäufern (FAV).** Short: eine Kerze handelt über das
Vortageshoch und hat `br` ≥ 0,55 (Initiativ-Käufer); binnen der nächsten 3 Kerzen schließt eine Kerze wieder unter
dem Vortageshoch → Signal an dieser Kerze. Stop = höchstes Hoch seit dem Ausbruch + 0,25 ATR. Long spiegelbildlich
am Vortagestief. Je Rand und Tag höchstens ein Signal.

**H4 Ausbruch mit Annahme und Rücktest (AAR).** Decke = höheres der beiden letzten Tageshochs. Annahme: ein
abgeschlossener 4h-Block schließt über der Decke mit positivem 4h-Delta. Danach binnen 16 Kerzen der erste Rücktest:
Tief ≤ Decke × 1,001 und Schluss > Decke → Long. Stop = Tief der Rücktestkerze − 0,25 ATR. Short spiegelbildlich am
2-Tage-Boden. Eine Annahme erzeugt höchstens einen Trade.

## Vergleich (Zufall im selben Umfeld)

Für H1 und H4: gleiche Richtung, gleiches Umfeld (Tagestrend + 4h-Bedingung), Einstieg an zufälligen Kerzen,
gleicher Stop-Abstand in % wie der Median der echten Trades, 2 R, 48 h; 20 Durchläufe, Seed 55. Für H2/H3:
Zufallseinstieg in gleicher Richtung an beliebigen Kerzen mit gleichem Stop-Median. Eine Regel ist nur interessant,
wenn sie diesen Zufall deutlich schlägt (nicht nur den Nullpunkt).

## Erfolgskriterium (vorab)

1. Training 2020–2023, je Familie ≥ 80 Trades: Mittel netto R > 0 und einseitige Untergrenze (Wochen-Bootstrap,
   10.000 Ziehungen, Seed 55) über 0 auf Holm-Stufe über 4 Tests (1,25 % / 1,67 % / 2,5 % / 5 %).
2. Validierung 2024 nur für im Training bestandene Familien: ≥ 25 Trades, Mittel netto R > 0, Mittel unter Stress
   > 0.
3. Bestanden in beiden → **Kandidat für einen Papier-Schatten**. Nicht bestanden → verworfen, keine Nachbesserung an
   denselben Jahren.

Nur berichtet, kein Test: Ziele 1,5 R und 3 R, Long/Short getrennt, Jahre einzeln, "ohne Orderflow-Bedingung".
