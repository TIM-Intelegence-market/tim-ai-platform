# S59: Schwankung verkaufen, wenn Optionen teuer sind (Vorab-Regeln)

Stand 24.12.2026, Version 1.0, **eingefroren** vor dem ersten Ergebnislauf. Anlass: Uzi 24.12. (17:42 Ortszeit), sich auf das zu konzentrieren, was TIM am besten kann, die
Schwankung, und dort einen Vorteil zu finden, als Antwort auf
den vorgeschlagenen Test auf alten Daten bis 2022. Rückblick, keine Papier-Trades, kein Echtgeld, nichts live. Ab 2025 wird keine
Datei geöffnet (`HOLDOUT_LOCK.json`).

## Frage

S15 hat gezeigt, dass GARCH die Schwankung der nächsten 4 Stunden besser vorhersagt als die 14-Tage-Schwankung (1 Tag nicht
belegt). Der Preis einer Option ist ein Preis für Schwankung. **Sind BTC-Optionen mit einem Tag Laufzeit im Schnitt zu teuer
(H1), und erkennt TIMs Prognose, an welchen Tagen (H2)?** In TIM nie getestet. Vorwissen: Bei BTC lag die eingepreiste
Schwankung in der Literatur meist über der eingetretenen; H1 ist deshalb kein TIM-Vorteil, H2 wäre einer.

## Daten

Deribit-Optionstrades (Zeit, IV, Seite) und Binance-Perp-5m-Kurse aus dem Archiv der S40, nur BTC. **Training 2020–2022**, darin
März 2020, Mai 2021, Luna und FTX. **Prüfung 2023–2024**, einmal, nur für bestandene Tests und erst
nach Uzis Wort. Dieselben Jahre dienten schon anderen
Studien (S40, S57), und das GARCH-Modell wurde in S15 auf
2023–2024 bestätigt, aber nie diese Frage. Eigene Familie außerhalb des Registers. Bestehen heißt „Kandidat“.

## Regel

- **Preis:** Median der IV aller Trades 08:00–09:00 UTC, bei denen ein Marktteilnehmer sofort zum Geldkurs **verkauft** hat
  (die Spanne ist damit bezahlt). Verfall am nächsten Tag 08:00 UTC, Strike höchstens 1,5 % vom Index, ohne Block-, Kombi- und
  Liquidationstrades, mindestens 3 Trades, sonst kein Fall.
- **Einstieg** 09:00 UTC: ein Call und ein Put am Geld verkauft, bewertet mit Black-76 aus dieser IV, Rest 23 Stunden, Zins 0.
- **Ausstieg:** Verfall. Verfallskurs = Mittel der Perp-Kurse 07:30–07:55 UTC (Deribit nimmt das Index-Mittel der letzten 30 Minuten).
  Keine Absicherung unterwegs, kein Stop. Ergebnis in BTC je 1 BTC Nennwert.
- **Kosten:** 0,03 % je Option (höchstens 12,5 % der Prämie), dazu 0,015 % Liefergebühr auch dort, wo Deribit sie erlässt.
  **Stress:** 2 IV-Punkte schlechterer Preis und doppelte Gebühren.
- **Kurslücken:** Fehlt eine Kerze, gilt der letzte Kurs davor (höchstens 24 Stunden alt). Kein Tag fällt deshalb weg.
- **Prognose:** GARCH(1,1) der S15 (4h, gleiche Schätzung, Lücken wie oben gefüllt, erstes Jahr nur Anlauf, neue Anpassung alle 30 Tage), Stand 08:00 UTC,
  fortgeschrieben auf 24 Stunden.
- **Teuer (H2):** IV geteilt durch Prognose liegt über dem Median der letzten höchstens 365 Tage (mindestens 90 Tage nötig).
  Wegen Anlauf und Vergleichszeit beginnt H2 frühestens Ende März 2021; März 2020 ist nur in H1 enthalten.

**H1:** jeden Tag verkaufen. **H2:** nur an teuren Tagen verkaufen.

## Bestehen (vorab)

1. **Zähllauf, ergebnisblind:** H1 mindestens 200 Tage, H2 mindestens 100 teure Tage, sonst kein Urteil.
   Gezählt am 24.12.2026 ohne Ergebnis: H1 1.044 von 1.096 Tagen (jeder Monat ab Februar 2020 fast vollständig), H2 288 teure
   und 340 übrige Tage. 33 von 315.648 Kurskerzen fehlen. Stichprobe zum Band: IV bis 1,5 % Abstand liegt im Mittel 0,1 bis
   0,4 Punkte über der IV bis 0,5 % Abstand, der Stress nimmt 2 Punkte.
2. **Training:** Wochen-Bootstrap (10.000 Ziehungen, Seed 59, einseitig), Holm über H1 und H2 (5 %). H1: Netto über 0. H2: Netto
   über 0 **und** besser als an den übrigen Tagen, es zählt der schlechtere der beiden p-Werte. Zusätzlich Netto über 0
   in jedem Kalenderjahr und Stress über 0 im ganzen Abschnitt.
3. **2023–2024:** dieselben Bedingungen für die bestandenen Tests.

Nur berichtet, kein Test: schlechtester Tag, größter Rückgang, H2 mit der einfachen 14-Tage-Schwankung statt GARCH, und ob an
Tagen mit hoher Prognose die **Bewegung größer** oder die **Richtung** erkennbar ist.

Durchgefallen heißt verworfen. Keine anderen Uhrzeiten, Laufzeiten, Strikes oder Schwellen auf denselben Jahren.

## Grenzen

Ungedeckt verkaufte Optionen haben begrenzten Gewinn und nahezu unbegrenztes Risiko; ein Bestehen wäre nie eine Handelsfreigabe.
Der Strike genau am Geld ist gerechnet, nicht gelistet. Der Perp-Kurs weicht leicht vom Deribit-Index ab. Sicherheiten und der
Kurs der hinterlegten BTC sind nicht enthalten. Strikes neben dem Geld können etwas teurer notieren; das enge Band und der
Stress fangen das nur teilweise auf. Seltene Abstürze zählen nur, soweit sie in den Daten liegen.
