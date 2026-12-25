# S60: Verkaufswand, Gamma, beides oder normale Zone (Vorab-Regeln)

Stand 24.12.2026, Version 1.0, **eingefroren** vor dem ersten zählenden Fall. Auftrag Uzi 24.12. 17:58 Ortszeit („gamma studie“, mit Tabelle der vier Gruppen und Messgrößen). Grundlage:
Abschnitt 4 des Plans in PR #595 (bleibt Entwurf) und Uzis Gegenprobe vom selben Tag. **Reine Beobachtung:** keine
Papier-Trades, kein Echtgeld, kein Signal, keine Änderung an TIM. Die Januar-Zählung (`gamma-record`) bleibt eingefroren,
S41 bleibt gesperrt.

## Frage

Fällt BTC nach dem Anlaufen einer Verkaufswand stärker, wenn dort auch eine Call-Marke aus den Optionen liegt?

| Gruppe | Bedeutung | Frage |
|---|---|---|
| G03 | Verkaufswand allein | Was bewirkt die Liquidität? |
| G02 | Call-Marke allein | Was bewirkt Gamma? |
| G04 | Verkaufswand mit Call-Marke | Entsteht ein Zusatznutzen? |
| G01 | normale Zone (runde 500er) | Was passiert ohnehin? |

## Daten (alles schon laufende TIM-Aufnahmen, nur gelesen)

- **Kurs und Wände:** Binance-Perp-Orderbuch, ein Stand je Minute. Kurs = Mitte zwischen bestem Kauf- und Verkaufskurs. Damit
  sind Kontakt, Wand und Reaktion am selben Markt und zur selben Zeit gemessen.
- **Options-Marken:** `gamma_levels.jsonl` (Deribit), je Stand vom Index auf den Perp umgerechnet. Stand höchstens 15 Minuten alt.
- **Orderflow:** Perp-Handel je 5 Minuten und Preisstufe (`perp_flow`).

## Begriffe

- **Verkaufswand:** TIMs bestehende Regel `orderbuch-mauern/1.2`: 50-USD-Stufe mit mindestens dem 5-Fachen der üblichen Menge,
  seit mindestens 30 Minuten (bleibt Wand ab dem 2,5-Fachen).
- **Call-Marke:** Call-Gamma-Marke (gesamt oder nächster Hauptverfall) oder einer der drei größten Call-Bestände (Open Interest).
  Jeder Fall trägt, ob wirklich eine **Call-Gamma-Marke** dabei war (`strict`). Nach dem Umspringen wirkt eine Marke 2 Stunden nach.
- **Spanne:** jede Zone reicht 0,3 % nach oben und unten (Uzis Regel, Breite geschätzt).
- **Mit** heißt: Marke höchstens 0,3 % neben der Wand. **Ohne** heißt: keine Call- oder Put-Gamma-Marke, kein Flip und
  keiner der je drei größten Bestände bzw. keine Wand innerhalb 0,6 %. Dazwischen ist unklar, der Fall zählt nicht.
- **Unbekannt ist nicht „ohne“:** Ist die Call-Gamma-Marke in den 2 Stunden davor einmal nicht bestimmbar oder das Orderbuch noch
  keine 30 Minuten durchgehend beobachtet, zählt der Kontakt nicht.

## Ein Fall

- Der Kurs tritt von unten in die Spanne ein und kam vorher, höchstens 24 Stunden zurück, von mindestens 0,8 % unter der Mitte,
  ohne die Spanne dazwischen zu berühren.
- Es zählt nur, was im Stand **vor** dem Kontakt bekannt war (höchstens 3 Minuten alt).
- **Dieselbe Kursbewegung zählt einmal:** nach jedem Fall vier Stunden Pause über alle Gruppen. Treffen mehrere Zonen in
  derselben Minute ein, gilt die Reihenfolge G04, G02, G03, G01, bei mehreren Wänden die größte.
- Lücken über 15 Minuten beenden eine Annäherung und machen das Ergebnis ungültig (Fall bleibt sichtbar, ohne Wert).
- **Nur Kontakte ab 25.12.2026 00:00 UTC zählen.** Ältere Aufnahmen dienten hier nur dem Zählen ohne Ergebnis.
- **Schon bekannt** waren vor dem Festlegen: Uzis Gegenprobe (08. bis 24.12., mit Kursänderungen nach 1 und 4 Stunden, 3 Call-Kontakte), ältere
  Zählungen von Gamma-Marken und der Chart vom 24.12. Diese Fälle zählen deshalb nicht mit.

## Messung

- **Hauptmessung:** Kursänderung 4 Stunden nach Kontakt, G04 minus G03. Erwartung: negativ. Tages-Bootstrap (10.000 Ziehungen,
  Seed 60), einseitig 5 %.
- **Forschung, ohne Urteil:** 15 Minuten und 1 Stunde; größte Gegenbewegung nach unten; Durchbruchstiefe über die Mitte; Anteil der
  Zeit in der Spanne; Käufe und Verkäufe in der Spanne in den drei 5-Minuten-Blöcken ab Beginn des Kontakt-Blocks; Absorption
  (mehr Käufe als Verkäufe, Kurs nach 15 Minuten nicht höher); Trend und Schwankung der 24 Stunden davor; Alter, Größe und
  Restdauer der Wand; die Vergleiche G04–G02, G03–G01, G02–G01; G04 nur mit Call-Gamma-Marke.

## Wann ausgewertet wird

- **Einmal**, sobald 40 Fälle G04 einen Vierstundenwert haben, spätestens am 30.06.2027. Es zählen alle Fälle bis genau zum
  40. G04, auch wenn später ausgewertet wird. Ein vorhandenes Ergebnis wird nicht überschrieben. Vorher gibt das Programm nur Fallzahlen aus.
- Unter 40 Fällen am Stichtag: **kein Urteil**.
- **Zusatznutzen belegt**, wenn G04 minus G03 negativ ist, p höchstens 5 % und der Unterschied mindestens 0,30 % beträgt. „Gamma“ darf es
  nur heißen, wenn die Fälle mit Call-Gamma-Marke (mindestens 10) dasselbe Vorzeichen zeigen, sonst nur „Options-Marke“.
- Auch dann ist es noch keine Handelsregel und keine Freigabe.

## Zähllauf ohne Ergebnis (11. bis 23.12.2026, 13 Tage)

37 Kontakte: G03 28, G01 4, G04 4, G02 1. Nur mit Call-Gamma-Marke wären es etwa 2 G04 statt 4. Hochgerechnet etwa neun G04 im Monat, das
Ziel also grob nach vier bis fünf Monaten. Vier Fälle sind eine dünne Grundlage, es kann auch deutlich länger dauern. Die Streuung der
Vierstundenwerte lag in Uzis Gegenprobe bei 1,6 %. 40 Fälle erkennen damit Unterschiede ab etwa 0,7 % zuverlässig (80 %), kleinere oft nicht.

## Grenzen

- **Alter einzelner Orders ist nicht messbar.** Das Buch zeigt nur Summen je Preis. Gemessen wird, seit wann die Stufe als Wand steht;
  nach einer Aufnahmelücke beginnt das neu, das Alter ist dann ein Mindestwert.
- Nach einem Neustart der Aufnahme fehlen weit entfernte Orders, die sich seitdem nicht geändert haben.
- Ob eine verschwundene Wand **gekauft oder zurückgezogen** wurde, sagt diese Zählung nicht.
- G02 kommt fast nie vor, weil an Call-Marken meist Wände stehen. „Gamma allein“ wird voraussichtlich ohne Aussage bleiben.
- Die normalen Zonen sind runde Marken und nicht nach Tageszeit, Trend oder Schwankung abgeglichen; beides wird je Fall mitgeschrieben.
- Options-Strikes sind runde Preise. Ein Unterschied zwischen G04 und G03 kann auch ein Effekt runder Zahlen sein; der Abstand zur
  nächsten Tausendermarke wird je Fall mitgeschrieben.
- Orderbuch und Optionen stammen von zwei Börsen. Nur die Verkaufsseite; Unterstützungen brauchen eine eigene Studie.
- Minutenstände verpassen Ausschläge innerhalb einer Minute.

## Durchführung

Die Aufnahmen laufen schon, es kommt kein neuer Dienst dazu. Aus dem Orderbuch werden Minutenstände gerechnet (`digest`, alle Tage eines
Zeitraums in einem Aufruf, damit Buch und Wandalter über Mitternacht erhalten bleiben), dann nur Fallzahlen (`count`), am Ende einmal `result`.

## Änderungen nach dem Einfrieren

- **1.1, 24.12.2026, vor dem ersten zählenden Fall:** Beim Orderflow las das Programm auch die Ordner anderer Coins (ETH, SOL, XMR) ein.
  Jetzt nur noch BTC. Regeln, Gruppen und Hauptmessung sind unverändert.
