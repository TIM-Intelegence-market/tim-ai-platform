# S43 – KI lernt Rückblick-Trades (Präregistrierung 1.0)

Auftrag Uzi (04.12.2026, über den Projekt-Chat): In echten historischen Bitcoin-Daten die Bewegungen im Rückblick mit
gutem Einstieg und Ziel markieren ("vorgefertigte Trades") und eine KI lernen lassen, die Lage davor an Orders und Volumen
zu erkennen. Wichtig: nur reale Daten. Getrennt von S42 (deren eingefrorene Regeln bleiben unberührt), gleiche Daten.

**Eingefroren 04.12.2026 vor jedem Lauf. Kein Modell trainiert, kein Ergebnis gesehen.**

## 1. Markierung (fest)
An jedem 30-m-Schluss (BTCUSDT-Perp, Binance-aggTrades, S42-Footprint-Daten) wird für Long und Short getrennt markiert,
ob ein Trade ab der nächsten Minuteneröffnung **+2 R vor −1 R innerhalb von 24 h** erreicht hätte; R = max(0,6 % des
Einstiegs, 1 ATR(14, 30 m)). Ausstieg wie S42 (Stop zuerst, Lücke durch den Stop zur Eröffnung, Ziel nur durchgehandelt).
Die Markierung blickt in die Zukunft; sie ist nur das Lernziel, nie ein Merkmal.

## 2. Merkmale (nur bis zum Kerzenschluss bekannt)
Relatives Volumen (log), Delta-Anteil der Kerze und der letzten 4, Netto-Fluss der letzten 16 Kerzen, Rendite über 4/16
Kerzen in ATR, ATR in %, Spanne in ATR, Schlusslage in der Kerze, Lage der volumenstärksten Preisstufe, Dünne der obersten
und untersten Stufe, Tageszeit (Sinus/Kosinus), Abstand zu Vortag H/L/VAH/VAL/POC und Vorwoche H/L in ATR (±5 begrenzt).
Standardisierung nur mit Trainingswerten. Grobe Orderbuch-Tiefe (ab 2023) ist in 1.0 nicht enthalten (Training 2020–22
hätte keine Werte); sie wäre eine eigene Folgestudie.

## 3. Modell
Je Seite eine logistische Regression (erklärbare Gewichte), gemitteltes SGD, 5 Durchläufe, Lernrate 0,01, L2 1e-4,
Seed 43, reines Python. Gelernt nur auf 2020–2023. Handeln, wenn der Wert einer Seite im obersten 1 % der Trainingswerte
liegt und die andere Seite nicht; eine Position zur Zeit. Keine Modellwahl, keine Schwellenwahl auf 2024.

## 4. Prüfung (einmal, 2024)
Bestanden, wenn auf 2024 gleichzeitig: n ≥ 30, Trefferquote über der Basisrate (einseitiger Binomialtest p ≤ 0,01),
mittleres Netto-R nach S42-Kosten und Funding > +0,15, Wochen-Bootstrap-Untergrenze (90 %) > 0, mit doppelten Kosten > 0.
Zahlen im Training werden nur beschreibend berichtet (dort gelernt, nicht aussagekräftig). Holdout 2025 bleibt gesperrt.
Ein Bestehen erlaubt nur einen Papier-/Schattenlauf vorwärts; Echtgeld bleibt gesperrt.

## 5. Ablauf
`python -m src.research_lab.studies.s43 train --daten … --funding … --out s43_train.json --modell s43_modell.json`
`python -m src.research_lab.studies.s43 valid --daten … --funding … --out s43_valid.json --modell s43_modell.json`
Tests: `tests/test_research_lab_s43.py`. Bericht mit beiden Läufen, Gewichten und Code-Stand.
Bezug: S8 (Orderflow-ML, Prognosegüte auf Spot-Minuten) und L1 (Lernschleife) messen Vorhersagegüte; S43 misst eine
Handelsregel nach Kosten und nutzt Perp-Footprint.
