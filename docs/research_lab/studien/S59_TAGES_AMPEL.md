# Tages-Ampel im Chart: woher die Zahlen kommen

Stand 24.12.2026. Anlass: Uzi 24.12. („ampel“). Reine Anzeige in `/chart`, nur BTC: keine Richtung, kein Trade, kein Test.
Code: `src/dashboard/day_light.py`.

## Regel

Prognose aus S59: GARCH der S15, Stand 08:00 UTC, fortgeschrieben auf 24 Stunden. „Unruhig“ heißt: über 67,93 % pro Jahr. Das ist
der Median der Prognosen, mit dem S59 selbst geteilt hat, kein neu gesuchter Wert. Die Ampel gilt von 08:00 bis 08:00 UTC.

## Nachgerechnet am 24.12.2026 (S59-Code, Daten der S40)

Bewegung = Abstand zwischen dem Kurs um 09:00 UTC und dem Mittel 07:30–08:00 UTC am Folgetag, ohne Vorzeichen.

| | Tage | Mittel | Median | jeder 5. Tag über | steigende Tage |
|---|---|---|---|---|---|
| unruhig | 359 | 3,12 % | 2,33 % | 4,99 % | 53 % |
| ruhig | 359 | 2,21 % | 1,61 % | 3,37 % | 47 % |
| unruhig 2021 / 2022 | 237 / 121 | 3,26 / 2,87 % | | | |
| ruhig 2021 / 2022 | 116 / 243 | 2,73 / 1,97 % | | | |

- **Zeitraum:** S59 las 2020–2022, aber 2020 ist nur Anlauf der Prognose. Die Zahlen gelten für 31.12.2020 bis 30.12.2022.
- **Live fest statt neu geschätzt:** Die Ampel nutzt die festen S15-Werte (`vol_4h.PARAMS`). Auf denselben 718 Tagen ergeben sie in
  97 % der Fälle dieselbe Farbe (3,16 gegen 2,22 %).

## Grenzen

- Die Trennlinie stammt aus denselben Tagen wie die Zahlen. Für spätere Jahre ist die Ampel nicht geprüft; 2023–2024 und 2025
  wurden nicht geöffnet.
- Der Abstand sagt nicht, wie weit der Kurs **zwischendurch** läuft. Für Stopps ist das eine Untergrenze.
- In sehr ruhigen Wochen liegt die Prognose weit unter der Trennlinie; dann sind 2,2 % eher zu hoch.
- Einmal mitgerechnet und nicht verwendet: Vergleich mit den letzten 150 Tagen statt mit dem festen Wert. Das trennt schlechter
  (2,85 gegen 2,33 %, 2021 gar nicht). Keine weiteren Trennlinien auf denselben Jahren.
