# S63 – 8-Quellen-Regel gegen Market read und Zufall: Bericht (27.12.2026)

**Urteil: KEIN URTEIL.** Das vorab festgelegte Gate ist verfehlt. Es wurde kein Gewinn, kein Verlust und keine Trefferquote gerechnet.
Plan: `../studien/S63_ACHT_QUELLEN_PRAEREGISTRIERUNG.md` (Version 0.4). Code: Commit `e8a13c4`.

## Zählung (ergebnisblind)

| | Training 10/2020–2023 | 2024 | nötig |
|---|---|---|---|
| Einstiege am Range-Rand insgesamt | 154 | 55 | – |
| Arm A, 8-Quellen-Regel | **0** | **1** | 60 / 30 |
| Arm B, Market read | 63 | **21** | 60 / 30 |
| Vorsprung von mindestens 1 Quelle in Handelsrichtung | 27 | 7 | – |
| Vorsprung von mindestens 2 Quellen | 7 | 1 | – |

Auch mit einer Schwelle von 1 Quelle wäre das Gate verfehlt. Die Datenreife war in beiden Abschnitten erfüllt (1.553 Prüftage, keine fehlende
Minutenkerze, 19 fehlende Spot-Stunden, vier fehlende Tage beim Open Interest).

## Warum Arm A fast nie handelt

Nach dem Gate wurde einmal zusätzlich geprüft, ob die 0 ein Programmfehler ist: nur die Verteilung der Stimmen, keine Kurse nach dem Einstieg.
Diese Auszählung stand nicht im Plan und ist rein beschreibend.

| Quelle im Training (154 Einstiege) | für den Trade | neutral | gegen den Trade |
|---|---|---|---|
| Struktur | 33 | 40 | 81 |
| Auktion | 15 | 100 | 39 |
| Orderflow | 16 | 79 | 59 |
| Positionierung | 0 | 150 | 4 |
| Makro | 12 | 100 | 42 |
| Orderbuch, Optionen, Gruppe | 0 | 154 | 0 |

- Die Zählung funktioniert: Einen Vorsprung von 3 Quellen gab es im Training 20-mal, 2024 neunmal. Fast immer zeigte er **gegen** den Einstieg (20 von 20 und 8 von 9).
- Der Rahmen handelt am Rand zurück zur Mitte. Struktur und Orderflow messen aber, wohin der Kurs zuletzt lief. Sie zeigen
  deshalb meist gegen die Rückkehr. Regel und Einstieg passen von der Bauart nicht zusammen.
- Drei Quellen haben in alten Daten keine Stimme, und die Positionierung ist fast immer neutral. Praktisch müssten drei von vier Quellen einig sein.

## Was daraus nicht folgt

- Nicht, dass die 8-Quellen-Regel schlecht ist. Sie wurde an dieser Art Einstieg nur nicht prüfbar.
- Nicht, dass die Gegenrichtung (mit den Quellen, gegen die Rückkehr) etwas verdient. Das hat niemand gerechnet, und 20 Fälle wären zu wenige.
- Schwelle, Zone und 2R-Rechnung werden nicht nachträglich gelockert (Plan, Abschnitt 9). Ein neuer Versuch wäre eine neue Studie mit neuem Auftrag.

## Grenzen

- Training bis 2023 statt 2022 ist eine Lockerung gegenüber dem Protokoll (Uzis Teilung).
- Trainings- und Validierungsjahre wurden für S63 nur gezählt, nie ausgewertet. Daten ab 2025 wurden nicht geöffnet.
- Zähldatei und Marktdaten liegen am Mac im Datenordner der Studie, nicht im Repo.
