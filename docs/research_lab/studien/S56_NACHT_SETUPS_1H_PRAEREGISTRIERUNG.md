# S56: Dieselben vier Familien eine Stufe größer (1h-Kerzen, weiter Stop) (Vorab-Regeln)

Stand 11.12.2026, nach S55. Diese Regeln stehen fest, **bevor** ein S56-Ergebnis gerechnet wurde.

## Warum, und was das statistisch kostet

S55 (15m) ist in allen vier Familien nicht bestanden. Der Grund ist sichtbar: Stops lagen im Median bei 0,36–0,69 %,
die Kosten fraßen 0,29–0,67 R je Trade, brutto lagen H1/H3 knapp über null. Dass enge Stops an den Kosten
scheitern, war schon vor S55 bekannt (S24/S42/S47/S51). S56 ist deshalb die **zweite Sicht auf dieselben Jahre**,
mit einer Änderung, die aus dieser alten Lehre folgt, nicht aus einer Feinjustierung: gleiche Logik auf 1h-Kerzen
und Stop mindestens 1,0 %. Weil die Jahre schon einmal angesehen wurden, gilt die Holm-Korrektur über **8 Tests**
(S55 + S56), und ein Bestehen bleibt "Hypothese für den Papier-Schatten", nie Beleg.

## Änderungen gegenüber S55 (sonst alles gleich)

- Kerzen: 1h, gebaut aus denselben 15m-Kerzen (Delta und `br` aus der Summe).
- EMA200, ATR (96 Kerzen), "8 Kerzen davor", "letzte 4 Kerzen", "binnen 3 Kerzen", "binnen 16 Kerzen" zählen
  1h-Kerzen. Tages- und 4h-Kontext unverändert.
- Stop: wie S55 je Familie, aber mindestens 1,0 % vom Signalschluss entfernt (sonst auf 1,0 % geweitet).
- Zeitausstieg 96 h (96 Kerzen). Ziel 2 R. Funding 0,01 % je 8 Kerzen.
- Kosten, Zufallsvergleich, Training 2020–2023, Validierung 2024 und Erfolgsregel wie S55, aber Holm über 8 Tests
  (Stufen 0,625 % … 5 %) und ≥ 60 Trades im Training.
