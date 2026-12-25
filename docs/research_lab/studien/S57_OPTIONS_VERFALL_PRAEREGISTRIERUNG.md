# S57: Kursbewegung rund um den Options-Verfall (Vorab-Regeln)

Stand 24.12.2026, Version 1.0, **eingefroren**. Uzi hat den Test auf alten Daten am 24.12.2026 um 16:53 Ortszeit freigegeben (Forschungsplan P6). Anlass: Uzi 24.12. „Wir brauchen einen Edge Researcher“, Schwerpunkt Gamma. Diese Regeln
stehen fest, bevor ein Ergebnis gerechnet wurde (Commit-Zeit = Beleg). Rückblick, keine Papier-Trades, kein Echtgeld,
nichts live. Ab 2025 wird keine Datei geöffnet (`HOLDOUT_LOCK.json`).

## Warum diese Idee

Weiss u. a. (2026), *Finance Research Letters* 107, 110340: An Tagen mit sehr vielen am Geld liegenden Deribit-Optionen
(oberstes Zehntel) fällt Bitcoin ab etwa 1 Stunde vor dem Verfall um 08:00 UTC und kehrt binnen 90 Minuten auf den Stand
von 07:00 zurück (Zeitraum 2021–2023 laut Sekundärquelle; Volltext nicht gelesen, Größe des Effekts unbekannt). Das ist
der einzige bekannte Gamma-Befund für Bitcoin mit fester Uhrzeit. In TIM nie geprüft (Forschungsplan P6, offen).

## Daten

S40-Bestand am Mac: Deribit-BTC-Optionstrades und Binance-Perp-BTCUSDT-5m-Bars, 2020-01-01 bis 2024-12-31.

- **Training 2020–2022, Prüfung 2023–2024** (Protokoll 3.2, Uzis „historisch ja“ vom 23.11.). Die Prüfung öffnet nur nach
  bestandenem Training, einmal.
- 2021–2023 überlappt mit der Veröffentlichung. Wirklich neu ist nur 2024; der Bericht nennt die Jahre einzeln.
- Eigene Familie außerhalb des Registers, wie S40.

## Regel

- **Größe des Verfalls:** offene Kontrakte je Strike gibt es rückwirkend nicht. Ersatz: gehandelte Kontrakte der letzten
  30 Tage plus heute bis 07:00 UTC (2 s Verzug) mit Verfall heute und Strike höchstens 3 % vom Kurs (Eröffnung der Kerze 06:55).
- **Großer Tag:** Größe im obersten Zehntel der letzten 365 Tage davor, mindestens 180 Tage Vorlauf. Kein Blick nach vorn.
- **H1:** Short 07:00 bis 08:00 UTC an großen Tagen.
- **H2:** Long 08:00 bis 09:30 UTC an großen Tagen, wenn der Kurs um 07:55 unter dem von 07:00 liegt.
- Einstieg und Ausstieg zur Eröffnung der jeweiligen 5m-Kerze, ohne Stop, gemessen in Prozent.
- Kosten Protokoll 1.3 als Taker: 0,16 % hin und zurück, Stress 0,32 %. Funding um
  08:00 UTC zählt nur, wenn es kostet, nie als Gewinn.

## Bestehen (vorab)

1. **Zähllauf, ergebnisblind:** je Hypothese mindestens 40 Fälle im Training, sonst **kein Urteil**.
   Gezählt am 24.12.2026 (29.07.2020 bis 31.12.2022, 886 Tage, ohne Ergebnis): H1 99, H2 53. Beide prüfbar.
2. **Training:** mittleres Netto über 0, Wochen-Bootstrap (10.000 Ziehungen, Seed 57, einseitig) mit Holm über beide
   Hypothesen (5 %), und brutto besser als dieselbe Uhrzeit an den übrigen Tagen.
3. **2023–2024:** mindestens 20 Fälle (sonst kein Urteil), mittleres Netto über 0. Bestanden heißt nur „Kandidat“,
   der auf neuen Daten bestätigt werden muss.

Durchgefallen heißt verworfen. Keine anderen Uhrzeiten, Schwellen oder Strike-Abstände auf denselben Jahren.
