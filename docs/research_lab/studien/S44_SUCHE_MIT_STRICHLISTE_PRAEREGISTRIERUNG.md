# S44 – Suche mit Strichliste (Präregistrierung 1.0)

Auftrag Uzi (05.12.2026): "forsche solange bis du ein belegten forschungsmuster hast". Stil nach Uzi: Zonen vom Tag,
Auslöser im Orderflow (Liquidity Grab, Absorption, Annahme), Stop auf Tagesmaß, Ziel nächste Zone, Halten Stunden bis Tage.
Gleiche Daten wie S42 (BTCUSDT-Perp, Binance-aggTrades, 30-m-Footprint, Minuten für Ausstiege).

**Eingefroren vor jedem Lauf. Keine der 40 Regeln wurde auf diesen Daten gerechnet.** Jede Regel zählt als Versuch,
auch wenn sie später niemand mehr anschaut. Nach dem Lauf werden keine Regeln, Schwellen oder Raster mehr geändert;
eine neue Idee wäre eine neue Studie mit neuer Strichliste.

## 1. Die Strichliste (40 Regeln, fest)
4 Zonengruppen × 5 Auslöser × Trendfilter an/aus = 40.
- Zonen: Vortag Hoch/Tief, Vortag VAH/VAL, Vorwoche Hoch/Tief, Vortag POC (Definition wie S42).
- Auslöser auf der geschlossenen 30-m-Kerze (ATR 14, relatives Volumen RV = Volumen / Median derselben halben Stunde der
  letzten 20 Tage, Delta-Anteil ds = (Kauf − Verkauf) / Volumen):
  - GRAB: Eröffnung auf einer Seite der Zone, Docht mindestens 0,1 ATR darüber hinaus, Schluss zurück. Long beim Grab
    unter der Zone, Short darüber. Stop hinter dem Docht + 0,1 ATR.
  - GRAB_RV: GRAB und RV ≥ 1,5.
  - GRAB_ABS: GRAB und Delta gegen die Handelsrichtung (Long: ds ≤ −0,10; Short: ds ≥ +0,10), also Absorption.
  - ANNAHME: Schluss mindestens 0,1 ATR jenseits der Zone, RV ≥ 1,5, Delta in Richtung (|ds| ≥ 0,10); Handel in Richtung
    des Durchbruchs, Stop 0,1 ATR hinter der Zone.
  - RETEST: ANNAHME innerhalb der letzten 4 Kerzen (lückenlos), seither alle Schlüsse auf der neuen Seite, jetzt Berührung
    der Zone (bis 0,1 ATR) und Schluss auf der neuen Seite. Stop hinter dem Docht + 0,1 ATR.
- Trendfilter TREND: nur in Richtung des Vortagestrends (Schluss Vortag über/unter dem Mittel der 20 Schlüsse davor);
  ALLE: ohne Filter.

## 2. Handel (fest)
- Einstieg Markt zur nächsten Minuteneröffnung nach Kerzenschluss. Eine Position zur Zeit je Regel. Liegt die Eröffnung
  schon jenseits des Struktur-Stops, entfällt der Handel. Trades ohne volle 72 h Daten bis Fensterende entfallen.
- Stop auf Tagesmaß: mindestens 0,5 × mittlere Tagesspanne der letzten 14 Tage (mind. 10 Tage vorhanden) vom Einstieg;
  liegt der Struktur-Stop weiter, gilt der Struktur-Stop.
- Ziel: nächste Zone (S42-Zonen des Tages) in Handelsrichtung mit mindestens 1,5 R, höchstens 3 R; sonst 3 R.
- Halten höchstens 72 h, dann Ausstieg zum Schluss. Ausstieg auf Minuten wie S42: Stop zuerst, Lücke durch den Stop zur
  Eröffnung, Ziel (Maker) nur wenn durchgehandelt.
- Kosten wie S42 (Bitunix): Einstieg Taker + Schlupf, Ausstieg Stop/Zeit Taker + Schlupf, Ziel Maker; echtes Funding aus
  Binance-Daten. Stresstest mit doppelten Kosten.
- Merkmale nur bis zum Kerzenschluss bekannt; Zonen aus Vortag/Vorwoche, Tagesspanne und Trend aus Vortagen.

## 3. Training (2020–2023, alle 40)
Eine Regel besteht das Training nur, wenn gleichzeitig:
n ≥ 100; mittleres Netto-R > +0,15; Wochen-Bootstrap-Untergrenze (90 %) > 0; mit doppelten Kosten > 0;
Weglassen je eines Jahres bleibt positiv (wie S36); Zufallskontrolle (gleiche Anzahl, Richtung, Stop- und Zielabstand,
zufällige 30-m-Einstiege, 5.000 Ziehungen, Seed 44, beide Seiten auf 30-m-Kerzen gerechnet) und Holm-Korrektur über
**alle 40** Versuche mit α = 0,05 (Regeln, die die Vorstufen nicht schaffen, zählen in der Holm-Anzahl mit).

## 4. Zwischenprüfung 2024 (einmal)
Nur Regeln, die das Training bestanden haben. Bestanden, wenn auf 2024 n ≥ 20 und mittleres Netto-R > 0 (Richtung bestätigt).
Besteht keine Regel das Training, wird 2024 nicht gerechnet und die Strichliste ist abgeschlossen (Ergebnis: kein Muster).

## 5. Schlussprüfung
- Pflicht: Live auf Papier, vorwärts, mit Gebühren und Funding, Regel unverändert. Urteil nach ≥ 30 Trades:
  mittleres Netto-R > 0 und kein Bruch der Richtung. Echtgeld bleibt gesperrt.
- Holdout 2025: Uzi hat am 05.12.2026 (Karte, 20:30 Ortszeit) "erst 2025, dann live" gewählt. Nur Regeln, die Training
  und 2024 bestanden haben, werden genau einmal auf 2025 gerechnet, dieselbe Hürde wie 2024 (n ≥ 20, Netto-R > 0), ohne
  Änderung. Besteht keine, bleibt 2025 ungeöffnet. Danach Live-Papier wie oben; 2025 nie in der Suche.

## 6. Ablauf
`python -m src.research_lab.studies.s44 train --daten … --funding … --out s44_train.json`
`python -m src.research_lab.studies.s44 check2024 --daten … --funding … --out s44_2024.json --train-result s44_train.json`
Tests: `tests/test_research_lab_s44.py`. Bericht mit allen 40 Zeilen (auch den schlechten).
Vorgänger, deren Ergebnis bekannt war (keine Strichliste, nur Kontext): S35a, S36, S37, S42 (Auktions-Muster an denselben
Zonen, alle netto negativ), S43. Neu gegenüber S42: Stop auf Tagesmaß statt 0,6 %, Halten bis 72 h, Ziel 1,5–3 R.
