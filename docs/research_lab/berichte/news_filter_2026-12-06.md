# News-Filter Rücktest – Bericht (06.12.2026)

STATUS: NICHT BESTANDEN (Vorab-Kriterium p < 0,10 verfehlt). Vorab-Festlegung: praeregistrierung.md (vor den Zahlen geschrieben).

## Daten
- 228 geschlossene Papier-Trades BTC 30m/15m/1h (24.10.–05.12.2026), 89 Perp-Trades (Zweitprobe). net_r mit Gebühren und Slippage.
- Schlagzeilen gibt es erst ab 12.11.2026 → Stufe 2 nur für 125 Haupt-Trades ab 13.11. prüfbar. Der Binance-Hack 29.10. liegt davor.
- 1m-Kerzen Binance Spot BTCUSDT (Okt–05.12.). Termine CPI/FOMC aus TIMs Termindatei.

## Ergebnis (Hauptbücher, ab 13.11., vorher −22,8 R)
| Regel | geblockt (Verl./Gew.) | Verlierer-R | Gewinner-R | Δ R | p (Zufall) |
|---|---|---|---|---|---|
| Stufe 1 Termine | 0 | 0 | 0 | 0 | – |
| Stufe 3 Markt allein | 58 (37/21) | −37,8 | +23,0 | +14,8 | 0,23 |
| Stufe 2 Wörter allein | 71 (46/25) | −36,7 | +21,8 | +14,9 | 0,37 |
| Stufe 2 Modellnote allein | 28 (19/9) | −20,8 | +9,0 | +11,7 | 0,09 |
| Gesamt (Wörter) | 33 (22/11) | −24,2 | +12,1 | +12,1 | 0,12 |
| Gesamt (Modellnote) | 26 (17/9) | −18,4 | +9,0 | +9,4 | 0,16 |
Perp-Zweitprobe: gleiche Richtung, kleiner (Gesamt +4,5 bis +6,6 R, p 0,15–0,23).

## Deutung
- Richtung stimmt: der Filter blockt etwa 2 Verlierer je Gewinner, fast nur Long-Käufe mitten in Abverkäufen (20.11., 03.12., 04.12.).
- Aber: alle geblockten Trades fallen auf 7 Tage / 9 Zeitfenster; die Bücher handeln oft denselben Moment. Effektiv ~9 Ereignisse, Zufallstest überschätzt die Sicherheit eher noch.
- Termine (CPI/FOMC) haben im Zeitraum keinen einzigen Trade berührt → Stufe 1 bringt hier nichts Messbares.
- Die Marktgegenprüfung allein leistet fast so viel wie mit Schlagzeile; die Schlagzeile schärft nur (weniger geblockt, ähnlich viel gespart).

## Grenzen
- Modellnote vergab Claude, nicht ein günstiges Modell; ohne Ergebnisse zu sehen, aber im Wissen um den Zweck.
- Zeit der Meldung = Veröffentlichungszeit im Feed (+2 min Puffer); echte Ankunftszeit nicht gespeichert.
- 3,5 Wochen Schlagzeilen, ein Marktregime (starker Abverkauf).

## Empfehlung
Nicht live einbauen. Stattdessen Schatten: Filter nur mitschreiben (blockt nichts), mit Ankunftszeit der Meldung und Note eines günstigen Modells; nach ~60 betroffenen Trades oder 8 Wochen erneut prüfen.

Skripte und Zwischendaten am Mac: ~/Documents/TIM/newsfilter-test (scripts/nf.py, scripts/eval.py, l_gefaehrlich.txt, rows_eval.json).

---

## News-Filter Rücktest – Vorab-Festlegung (06.12.2026, vor Sichtung der Ergebnisse)

Ziel: Hätte ein 3-Stufen-News-Filter TIMs Papier-Verlusttrades verhindert, ohne Gewinner zu kosten?
Nur Rückrechnung auf vorhandenen Papier-Journalen. Live-TIM unverändert. Kein Holdout 2025 (alle Daten Okt–Dez 2026).

## Daten
- Trades: Papier-Journale BTC 30m, 15m, 1h (Haupt), Perp 15m/1h (Zweitprobe), Status CLOSED, mit Füllzeit, Füllung bis 05.12.2026 23:59 UTC.
  Ergebnis = net_r aus dem Journal (Gebühren und Slippage schon drin).
- Termine: TIM-Termindatei CPI/FOMC (data/macro/calendar.json).
- Schlagzeilen: data/news/headlines.jsonl (RSS CoinDesk, Cointelegraph, CNBC, MarketWatch; erst ab 12.11.2026 22:29 UTC).
- Markt: Binance-Spot BTCUSDT 1m-Kerzen (data.binance.vision).

## Regeln (Entscheidung zum Füllzeitpunkt t, nur Daten mit Zeitstempel < t)
- S1 Termin: t liegt in [Termin − 30 min, Termin + 90 min].
- S2 Schlagzeile: eine Meldung mit Zeit in [t − 120 min, t − 2 min] gilt als "gefährlich".
  Variante K (Schlüsselwörter, fest unten) und Variante L (Sprachmodell-Note 0–3, blind ohne Preise/Ergebnisse, Note 3 = gefährlich).
- S3 Markt: in den 60 Minuten vor t ist das Volumen ≥ 3× oder die Spanne (Hoch−Tief) ≥ 3× des Medians der 60-Min-Fenster der 7 Tage davor.
- Gesamtfilter = S1 ODER (S2 UND S3). Geblockter Trade fällt weg (0 R).
- S2-Prüfung nur für Trades mit t ≥ 13.11.2026 00:00 UTC (Feed-Abdeckung).

Schlüsselwörter (Variante K, Groß/Klein egal): hack, hacked, exploit, drained, stolen, breach, bankrupt, insolven, halt, suspend, freeze, frozen, outage, delist, lawsuit, charged, sec sues, ban, emergency, collapse, crash, plunge, liquidat, depeg, war, missile, attack, default.

## Bewertung
- Je Stufe und gesamt: Zahl geblockter Trades, davon Verlierer/Gewinner, geblockte R-Summe, R-Summe vorher/nachher.
- Zufallsvergleich: gleich viele Trades zufällig blocken (10.000 Mal), Anteil Zufallsläufe mit mindestens gleicher Verbesserung = p.
- Erfolg nur, wenn Gesamtfilter die R-Summe der Hauptbücher um ≥ 2 R verbessert, mehr Verlierer-R als Gewinner-R blockt und p < 0,10.
- Sonst: nicht bauen. Kleine Stichprobe und überlappende Bücher (gleiche Marktmomente) werden im Bericht genannt.

## Schatten seit 06.12.2026
src/dashboard/news_filter_shadow.py schreibt data/journal/tim_news_filter_shadow.jsonl (nur mitschreiben). Prüftermin 24.01.2027: news_filter_shadow.evaluate() auf die Journale, gleiche Erfolgsregel wie oben.
