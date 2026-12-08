# S50: Erschöpfung am Zonenrand mit Futures-Orderflow (Vorab-Regeln)

Stand 08.12.2026, Folgeschritt aus S49 (verworfen). Diese Regeln stehen fest, bevor ein Ergebnis gelesen wurde.
Status: **Rückblick + Hinweis**, keine Änderung am Zonen-Urteil, kein Echtgeld, kein Holdout 2025.

## Frage

S49 las den Orderflow aus TIMs Spot-Daten. Am Referenzfall (Short 08.12., Hoch 13:18 Ortszeit) zeigte Spot keine
Erschöpfung: die größten Spot-Käufe kamen erst 12:15–12:16 UTC, das Spot-Delta blieb positiv. Uzi liest den
Futures-Markt (Binance USD-M Perp, dort 8–12× mehr Volumen). Zwei Fragen, in dieser Reihenfolge:

1. **Referenzfall:** Hätten die Futures-Daten am Short vom 08.12. die Erschöpfung früher gezeigt als TIMs späten
   Einstieg (12:31 UTC)? Bericht je Prüfpunkt 12:20 bis 12:30 UTC, dazu große Futures-Orders und Delta je 5 Minuten
   von 12:00 bis 12:40 UTC. Das ist nur Anschauung, kein Beleg.
2. **Alle Besuche:** Bringt die unveränderte Regel `zonen-frueh/1` (S49 inkl. Nachtrag 1.1) mit Futures- statt
   Spot-Orderflow nach Kosten mehr als der späte Einstieg?

## Regel

Genau `zonen-frueh/1` (Druck, Erschöpfung, noch am Rand; Einstieg, Stop, Ziele, Kosten, ein offener je Richtung),
nur die Orderflow-Quelle ist der eigene Futures-Mitschnitt (`data/perp_flow`, Footprint-Eimer 5 Minuten, große
Taker-Orders). Kurse (1-Minuten-Kerzen, Zone, Einstieg) bleiben Spot wie im Zonen-Urteil.

Große Orders: Der Mitschnitt hält je Tag die größten Orders (beim Sammeln laufend auf 2.000 gekürzt). Damit kein
Wissen aus dem späteren Tag in einen Prüfpunkt fällt, gilt eine **einheitliche Untergrenze F** für alle Tage:
F = größter Wert über alle Tage der 2.000.-größten Order des Tages (in USD). Jede Order ab F ist an jedem Tag sicher
erhalten geblieben. Tage mit weniger als 2.000 Orders wurden nie gekürzt (Untergrenze 100.000 USD). F wird berichtet.

Gruppen (zwei Tests, Bonferroni): **P** alle Treffer, **P_T** nur mit Tagestrend. Vergleich: **S** (Zonen-Urteil roh,
Spot, wie in S49).

## Daten

Dieselben 348 Besuche wie S49 (12.11.–08.12.2026). Futures-Tage aus `data/perp_flow` und `data/perp_flow/archive`.
Lücken laut `state.json` werden berichtet; ein Prüfpunkt mit weniger als 80 % belegten Eimern zählt als
"keine Messung" (wie in S49).

## Erfolgskriterium (vorab, wie S49)

Kandidat nur, wenn mindestens 30 Trades, Tages-Bootstrap-Untergrenze (1,25 %) des Mittels netto R über 0, auch mit
Protokoll-Kosten über 0, und Summe netto R höher als S. Der 08.12. zählt nicht ins Urteil.

Auch ein Kandidat ändert nichts am Zonen-Urteil: Er muss sich live an 30 neuen Trades bestätigen, und nur Uzi
entscheidet über eine Übernahme.

## Bekannte Schwächen (vorab)

- Gleiche Besuche wie S49 und frühere Varianten: dritte Prüfung derselben Familie auf denselben Daten. Das Ergebnis
  ist nur ein Hinweis.
- Die Wahl "Futures statt Spot" stammt aus dem Referenzfall; deshalb zählt der 08.12. nicht.
- F ist aus den Daten des ganzen Zeitraums bestimmt (eine Zahl, nicht je Trade); berichtet, nicht nachgestellt.
