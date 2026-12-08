# S45 – Durchbruch und Weiterlaufen (Präregistrierung 1.0)

Fortsetzung der Suche nach Uzis Auftrag vom 05.12.2026 ("forsche solange bis du ein belegten forschungsmuster hast").
S44 (40 Regeln) hat im Training keine Regel bestehen lassen; bekannt aus S44-Training: "Annahme" (Durchbruch mit Volumen,
Weiterlaufen) lag vor "Grab"; beste Annahme-Regel netto +0,11 R, unsicher; Kosten etwa 0,09 R je Trade.
S45 prüft deshalb Durchbruch-und-Weiterlaufen mit günstigerem Einstieg (Limit an der durchbrochenen Zone).

**Eingefroren vor jedem Lauf. Keine der 40 Regeln wurde gerechnet.** Weil die Idee aus dem S44-Training stammt, zählt die
Holm-Korrektur über **alle 80 Versuche (S44 + S45)**; 2024 ist die erste unabhängige Prüfung. Danach keine Änderung.

## 1. Die Strichliste (40 Regeln, fest)
4 Zonengruppen (wie S44: Vortag H/L, Vortag VAH/VAL, Vorwoche H/L, Vortag POC) × 5 Einstiege × Trendfilter an/aus (wie S44).
Annahme = geschlossene 30-m-Kerze, Eröffnung auf einer Seite der Zone, Schluss mindestens 0,1 ATR jenseits, RV ≥ 1,5 und
Delta in Richtung (|ds| ≥ 0,10). Stark = RV ≥ 2,0 und |ds| ≥ 0,20. Handel in Richtung des Durchbruchs.
- LIMIT_ZONE: Annahme, Limit-Order genau an der Zone.
- LIMIT_HALB: Annahme, Limit-Order in der Mitte zwischen Zone und Schluss der Annahme-Kerze.
- STARK_LIMIT: starke Annahme, Limit an der Zone.
- ZWEI_LIMIT: Annahme, dann schließt die direkt folgende Kerze ebenfalls mindestens 0,1 ATR jenseits; Limit an der Zone.
- STARK_MARKT: starke Annahme, Markt zur nächsten Minuteneröffnung.

## 2. Handel (fest)
- Limit gilt 4 h (8 Kerzen) ab Kerzenschluss; gefüllt nur, wenn eine Minute den Limitpreis durchhandelt (Long: Tief < Limit).
  Ungefüllt = kein Trade, keine Kosten; die offene Order sperrt neue Signale dieser Regel bis zum Verfall.
- Stop: Zone − 0,1 ATR, mindestens 0,5 × mittlere Tagesspanne (14 Tage) vom Einstieg (wie S44). Ziel nächste Zone
  1,5–3 R, sonst 3 R. Halten höchstens 72 h; Trades ohne volle 72 h Daten entfallen. Minutenausstieg wie S44
  (Stop zuerst, Lücke zur Eröffnung, Ziel nur durchgehandelt); in der Füllminute eines Limits zählt nur der Stop.
- Kosten: Limit-Einstieg Maker 0,02 % ohne Schlupf; Markt-Einstieg und Ausstiege wie S42/S44; echtes Funding;
  Stresstest doppelte Gebühren und Schlupf (Funding einfach). Eine Position zur Zeit je Regel. Öffnet die Füllminute
  schon jenseits des Stops, gilt die Eröffnung als Stopkurs.

## 3. Training (2020–2023)
Bestehen nur, wenn gleichzeitig: n ≥ 100; Netto-R > +0,15; Wochen-Bootstrap-Untergrenze (90 %) > 0; doppelte Kosten > 0;
Weglassen je eines Jahres positiv; Zufallskontrolle (gleiche Anzahl, Richtung, Stop-/Zielabstand und Einstiegskosten,
zufällige 30-m-Einstiege, 5.000 Ziehungen, Seed 45, beide Seiten auf 30-m-Kerzen, 72 h) mit Holm über 80 Versuche,
α = 0,05.

## 4. Prüfung 2024 (einmal)
Nur bestandene Regeln. Bestanden bei n ≥ 30, Netto-R > 0 und mit doppelten Kosten > 0.

## 5. Danach
Wie S44 (Uzi selbst per Entscheidungskarte im Projekt-Thread, 05.12.2026 20:30 Ortszeit: "erst 2025, dann live"): Regeln, die Training und 2024 bestehen, einmal auf 2025 mit derselben
Hürde wie 2024, ohne Änderung; dann Pflicht Live-Papier (≥ 30 Trades, Netto-R > 0). Echtgeld gesperrt.

## 6. Ablauf
`python -m src.research_lab.studies.s45 train --daten … --funding … --out s45_train.json`
`python -m src.research_lab.studies.s45 check2024 --daten … --funding … --out s45_2024.json --train-result s45_train.json`
Tests: `tests/test_research_lab_s45.py`. Bericht mit allen 40 Zeilen.
