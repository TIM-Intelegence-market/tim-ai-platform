# S61: Gamma-Wände mit Kaufmauer und mit Tagesmarken (Vorab-Regeln)

Stand 25.12.2026, Version 1.0, **eingefroren** mit dem Merge, vor dem ersten zählenden Fall. Auftrag Uzi 25.12. 18:36 Ortszeit:
„Walls together with the order book and daily levels … wir legen mehr focus darauf“. **Reine Beobachtung:** keine Papier-Trades,
kein Echtgeld, kein Signal, keine Änderung an TIM.

## Was es schon gibt

| Zählung | Frage | Bleibt |
|---|---|---|
| Januar-Zählung (`gamma-record`) | Halten Call- und Put-Wände besser als beliebige Marken? | eingefroren |
| S60 | **Verkaufs**mauer mit Call-Marke gegen Verkaufsmauer allein | eingefroren, keine Ergebnisse vorab |
| Zählung 24.12. (`gamma-einstiege`) | Wände mit Tagesmarken der letzten 14 Tage: 14/26 gegen 157/314 daneben | verbraucht, Anlass für H2 |

Es fehlen die **Kaufseite** im Orderbuch und die **Tagesmarken** mit genug neuen Fällen. Nur das prüft S61.

## Zwei Fragen

- **H1, Kaufmauer:** Steigt BTC nach dem Anlaufen einer Kaufmauer von oben stärker, wenn dort auch eine Put-Marke liegt (G04),
  als an einer Kaufmauer ohne Options-Marke (G03)? Das Spiegelbild von S60.
- **H2, Tagesmarke:** Wird der Kurs an einer Options-Marke (Call-Marke von unten, Put-Marke von oben) stärker abgewiesen, wenn
  dort auch eine Tagesmarke liegt („mit“), als ohne Tagesmarke („ohne“)?

Alle drei zusammen (Options-Marke, Mauer und Tagesmarke) sind für ein Urteil zu selten und werden nicht getrennt ausgewertet.

## Daten (laufende TIM-Aufnahmen, nur gelesen)

Wie S60: Binance-Perp-Orderbuch als Minutenstand, `gamma_levels.jsonl` (Deribit, auf den Perp umgerechnet, höchstens 15 Minuten
alt). Neu: Tageshoch und Tagestief aus `perp_flow` (Perp-Handel je 5 Minuten).

## Begriffe

- **Kaufmauer:** TIMs Regel `orderbuch-mauern/1.2`, unverändert, Kaufseite.
- **Put-Marke / Call-Marke:** Gamma-Marke der Seite (gesamt oder nächster Hauptverfall) oder einer ihrer drei größten Bestände.
  `strict` heißt: eine Gamma-Marke war dabei. Marken wirken nach dem Umspringen 2 Stunden nach.
- **Tagesmarke:** Hoch oder Tief eines der letzten **7 abgeschlossenen UTC-Tage** (Tageswechsel 01:00 Ortszeit im Winter). Der laufende Tag zählt nicht. Fehlt einer
  der 7 Tage (unter 280 von 288 Blöcken), zählt der Kontakt nicht.
- **Spanne:** jede Zone reicht 0,3 % nach oben und unten (Uzis Regel). **Mit** heißt höchstens 0,3 % daneben, **ohne** heißt nichts
  innerhalb 0,6 %. Dazwischen ist unklar, der Fall zählt nicht.
- **Unbekannt ist nicht „ohne“:** wie in S60 (Gamma-Marke der Seite nicht bestimmbar; bei H1 auch Orderbuch unter 30 Minuten beobachtet).

## Ein Fall

- Der Kurs tritt in die Spanne ein und kam vorher, höchstens 24 Stunden zurück, von mindestens 0,8 % Abstand, ohne die Spanne
  dazwischen zu berühren. Es zählt nur, was im Stand vor dem Kontakt bekannt war. Lücken wie in S60.
- **Eine Bewegung zählt einmal:** nach jedem Fall vier Stunden Pause je Frage und Seite. Bei H1 gilt in derselben Minute die Reihenfolge
  G04, G02 (Put-Marke allein), G03. Bei H2 entscheidet die zuerst erreichte Marke, auch wenn sie unklar ist. Für die
  verschobenen Marken gilt zusammen eine eigene Pause je Seite.
- **Nur Kontakte ab 28.12.2026 00:00 UTC zählen.** Die Kaufseite wird gespiegelt gerechnet (Kehrwert des Preises), damit beide
  Seiten genau dieselben Regeln haben. Negativ heißt immer: die Zone hat den Kurs abgewiesen.

## Messung

- **Hauptmessung je Frage:** Kursänderung 4 Stunden nach Kontakt, H1 G04 minus G03, H2 „mit“ minus „ohne“. Tages-Bootstrap
  (10.000 Ziehungen, Seed 60), einseitig **2,5 %** je Frage, weil es zwei Fragen sind.
- **Beide Seiten zählen gleich viel:** H2 rechnet den Unterschied für Call- und Put-Marken getrennt und mittelt beide zu gleichen Teilen.
  Sonst könnte in einem Trend allein die verschiedene Mischung der Seiten wie ein Effekt aussehen.
- **Gegenprobe H2:** dieselben Options-Marken um 1,2 / 1,6 / 2,0 / 2,4 % nach oben und unten verschoben, ohne echte Options-Marke
  innerhalb 0,6 %, mit denselben Tagesmarken. So zeigt sich, ob die Options-Marke etwas beiträgt oder nur die Tagesmarke wirkt.
- **Forschung, ohne Urteil:** „gehalten“ (Kurs geht in 4 Stunden nie über die Spanne hinaus), 15 Minuten, 1 Stunde, größte Bewegung
  weg von der Zone, Durchbruchstiefe, Trend und Schwankung davor, Abstand zur Tausendermarke.

## Wann ausgewertet wird

- H1 und H2 je **einmal**: H1 beim 40. G04, H2 beim 80. „mit“ (jeweils mit Vierstundenwert), spätestens am 30.06.2027. Vorher gibt das
  Programm nur Fallzahlen aus. Ein vorhandenes Ergebnis wird nicht überschrieben.
- Weniger Fälle am Stichtag, unter 40 Vergleichsfälle oder unter 10 Fälle in einer Gruppe je Seite: **kein Urteil**.
- **Belegt**, wenn der Unterschied mindestens 0,30 % in die erwartete Richtung beträgt und p höchstens 2,5 % ist. Zusätzlich:
  - H1 darf nur „Gamma“ heißen, wenn die Fälle mit Put-Gamma-Marke (mindestens 10) dasselbe Vorzeichen zeigen, sonst „Options-Marke“.
  - H2 heißt nur dann „Options-Marke mit Tagesmarke“, wenn „mit“ auch gegen die verschobenen Marken mit Tagesmarke mindestens 0,30 %
    besser ist (p höchstens 5 %, mindestens 40 verschobene Fälle, 10 je Seite). Sonst lautet das Urteil: **Unterschied
    belegt, Beitrag der Options-Marke offen**.
- **H2 wartet auf S60:** H2 enthält Kontakte der Verkaufsseite, die auch S60 misst. Das Programm rechnet H2 deshalb erst, wenn das Ergebnis
  von S60 vorliegt. Der Schnitt beim 80. Fall bleibt derselbe. H1 betrifft nur die Kaufseite und wartet nicht.
- Das Ergebnis nennt Tage mit unter 23 Stunden Orderbuch und Tage ohne Tagesmarken, weil dort Fälle fehlen können.
- Auch „belegt“ ist keine Handelsregel und keine Freigabe.

## Zähllauf ohne Ergebnis

- **H2** (04.11. bis 25.12., 51 Tage, Kurs aus den 5-Minuten-Options-Ständen statt aus dem Orderbuch): 38 „mit“, 38 „ohne“, 28 unklar.
  Das sind etwa 22 „mit“ im Monat, 80 also etwa **Mitte April 2027**, ausgewertet nach S60 (Schätzung dort: vier bis fünf Monate). Die 7 Tage wurden nach diesen Fallzahlen gewählt, ohne
  Ergebnisse zu sehen: Mit nur dem Vortag gab es 11 „mit“ in 51 Tagen.
  Verschobene Marken mit Tagesmarke: 66. Die knappste Gruppe ist „ohne“ auf der Verkaufsseite (12 in 51 Tagen).
- **H1** (11. bis 25.12., nur aus dem Log der angezeigten Gamma-Zonen, ohne große Put-Bestände): 4 Kontakte in 12 beobachteten Tagen, also
  etwa 10 im Monat, 40 etwa **Ende April 2027**. Dünne Grundlage. Der genaue Zähllauf aus dem Orderbuch steht noch aus, weil der Mac
  gerade ausgelastet ist. Er ändert keine Regel.
- Bei 1,6 % Streuung (Uzis Gegenprobe) erkennt H2 mit 80 gegen 80 Fällen Unterschiede ab etwa 0,7 % zuverlässig (80 %), H1 ab etwa
  0,9 bis 1,0 %. Kleinere oft nicht.

## Grenzen

- Alle Grenzen von S60 gelten auch hier (Alter einzelner Orders, runde Strikes, zwei Börsen, Minutenstände).
- „Mit“ und „ohne“ liegen verschieden im Markt: Marken ohne Tagesmarke liegen öfter außerhalb der letzten Handelsspanne. Trend und
  Schwankung werden mitgeschrieben, aber nicht herausgerechnet; dafür ist die Gegenprobe da.
- H1 und H2 teilen auf der Kaufseite viele Kontakte und sind keine unabhängigen Belege füreinander.
- Das Spiegeln über den Kehrwert verschiebt die Schwellen um höchstens ein Hundertstel ihrer Breite (0,300 % wird 0,301 %).

## Durchführung

Programm `src/research_lab/studies/s61.py`, kein neuer Dienst. Nötig ist nur, dass Orderbuch, `perp_flow` und `gamma_levels` weiterlaufen
und **nicht gelöscht** werden. Minutenstände (`digest`, alle Tage in einem Aufruf), dann `count`, am Ende je einmal `h1` und `h2`.
Die Minutenstände der Kaufseite tragen eine eigene Endung; das Programm weist die Dateien von S60 ab.
