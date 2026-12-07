# S48: Preis-Wirkung und Absorption (Vorab-Regeln)

Stand 07.12.2026, Uzi "go" nach dem Reel von Fabio Valentini ("Price Impact Efficiency").
Diese Regeln stehen fest, bevor ein Ergebnis gelesen wurde. Status: **Erkundung** auf einer
Stichprobe, kein Signal, keine Order-Regel.

## Frage

Wenn in einer Minute viel aggressiv verkauft wird, der Kurs sich dabei aber kaum bewegt
(niedrige Preis-Wirkung), steigt der Kurs danach öfter als nach einer Minute mit gleich viel
Verkaufsdruck und großer Bewegung? Und spiegelbildlich für Käufe.

## Daten

- Binance Spot BTCUSDT aggTrades, Tagesarchive (Prüfsumme geprüft), verdichtet zu Minuten
  (`agg/`: Kauf- und Verkaufsmenge, `px/`: erster, letzter, höchster, tiefster Preis).
- Nur Trainingszeitraum 2020-01-01 bis 2022-12-31, jeder 10. Tag (110 Tage). Validierung
  (2023–2024) und Holdout (ab 2025) bleiben unberührt.

## Kennzahl

- Bewegung in Basispunkten: `|letzter - erster Preis| / erster Preis * 10 000`.
- Aggressive Menge: Kauf + Verkauf (BTC).
- Preis-Wirkung = Bewegung / aggressive Menge (wie `price_impact_efficiency` in
  `src/orderflow/metrics.py`, dort in Preis-Einheiten).

## Ereignisse (je Minute m, Vergleich nur mit den 240 Minuten davor am selben Tag)

- **VERKAUF_ABSORPTION**: Verkauf > Kauf, Verkauf ≥ 95. Perzentil der Vorlauf-Verkäufe,
  Preis-Wirkung ≤ 25. Perzentil der Vorlauf-Wirkung, letzter Preis ≤ erster Preis.
- **VERKAUF_IMPULS** (Vergleich): gleich, aber Preis-Wirkung ≥ 75. Perzentil.
- **KAUF_ABSORPTION** und **KAUF_IMPULS**: spiegelbildlich (Kauf > Verkauf, letzter ≥ erster).
- Erste 240 Minuten jedes Tages sind Vorlauf; Ereignisse nur bis 66 Minuten vor Tagesende.
- Pro Art wird nach einem gezählten Ereignis 30 Minuten lang keines mehr gezählt.

## Einstieg

- **A (sofort)**: Schlusskurs der Ereignisminute.
- **B (bestätigt, wie im Video)**: in den 5 Minuten danach die erste Minute k, in der
  (1) kein neues Tief unter dem Tief der Ereignisminute entstand (bis einschließlich k),
  (2) der Schlusskurs über dem Eröffnungskurs der Ereignisminute liegt und
  (3) mehr aggressiv gekauft als verkauft wird. Einstieg zum Schlusskurs von k.
  Spiegelbildlich für die Kauf-Arten. Kommt k nicht, kein Fall.

## Ergebnis

- Rendite in Basispunkten nach 15, 30 und 60 Minuten, in Richtung Umkehr
  (Verkauf-Arten: long, Kauf-Arten: short), ohne Kosten.
- Kennzahlen: Anzahl, Mittelwert, Median, Trefferquote, 95-%-Bootstrap-Intervall des
  Mittelwerts (10 000 Ziehungen, Seed 20261207).
- Kosten-Schwelle: Protokoll-Grundkosten hin und zurück = 16 Basispunkte
  (2 × (0,05 % Gebühr + 0,03 % Schlupf)).

## Urteil

- **Weiter prüfen** nur, wenn bei Einstieg B für mindestens einen Zeitraum die Absorption
  besser ist als der Impuls derselben Seite, mindestens 100 Fälle hat und die untere Grenze
  des Intervalls über 0 liegt. Erst dann eine eigene, vollständige Studie mit Validierung.
- Sonst: **verworfen** in dieser Form. Die Kennzahl bleibt als Beobachtung im Orderflow.
- Mittelwert über 16 Basispunkte wäre nötig, damit es nach Kosten überhaupt trägt.
