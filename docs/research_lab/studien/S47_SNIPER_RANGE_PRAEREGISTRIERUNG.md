# S47 – Sniper-Einstiege an Range-Rändern (Präregistrierung 1.0)

Uzi 07.12.2026: "go sniper" auf seinen Bauplan "Live-Test Sniper-Entries Range (Orderflow)". Diese Studie ist der
rückblickende, trade-basierte Teil davon. Eingefroren vor dem ersten Ergebnis, nach Prüfung durch den studien-pruefer (Aufwärmstart 2020-01-01, anteiliges Profilraster, Jahresregel, Maker-Füllung nachgebessert). Code: `src/research_lab/studies/s47.py`.

## 1. Frage und Rahmen

**H1:** Gegenbewegungen an den Rändern einer Seitwärtsphase sind mit Orderflow-Bestätigung (Setups A, B, C) nach
Kosten besser als dieselben Einstiege ohne Bestätigung (Basis).

- Markt: Binance USD-M BTCUSDT-Perp. Daten: Footprint-Tage aus S42 (alle aggTrades, Minuten mit Kauf-/Verkaufsvolumen,
  30-m-Footprint je Preisstufe von 0,02 %). Uzis Plan nennt Bybit. Für Bybit gibt es keine gleichwertige freie
  Historie, deshalb Binance.
- Weg H (Uzi 23.11.2026): Training 2020–2022, Validierung 2023–2024. **2025 wird nie gelesen** (Code verweigert es).
- Nur Papier. Kein Schlüssel und keine Order, Echtgeld bleibt gesperrt.
- Vorbelastung: 2023 und 2024 wurden für verwandte Zonen-Muster schon benutzt (S42 bis S46). Ein Bestehen hier ist
  deshalb nur ein Filter. Der eigentliche Beleg bleibt der Vorwärts-Papierlauf (Plan Phase 2/3).

## 2. Was rückblickend nicht geht (nur vorwärts)

- B mit Nachlegen und versteckten Orders (Refill/Iceberg): Das braucht das volle Orderbuch. TIM nimmt es erst seit
  17.11.2026 auf.
- Die Maker-Warteschlange. Rückblickend gilt eine Limit-Order nur als gefüllt, wenn der Preis in der ersten Minute
  durch sie hindurch handelt.
- Stacked Imbalances im 5-m-Takt. Die S42-Daten haben den Footprint je Preisstufe nur in 30 m, deshalb liest C den
  Stack aus der nächsten geschlossenen 30-m-Kerze.

## 3. Range (fest)

- Ränder = Value Area 70 % aus dem Volumen der letzten 24 h, also der 48 geschlossenen 30-m-Kerzen. Es müssen mindestens
  44 vorhanden sein. Das Raster ist logarithmisch mit 0,02 % je Stufe; jede Footprint-Zelle wird nach Überlappung anteilig verteilt (kein Rasterversatz). Die Value Area wird alle 30 m neu gerechnet,
  dabei zählen nur Kerzen, die vor dem Zeitpunkt geschlossen haben. POC ist die Stufe mit dem meisten Volumen.
- Mindestbreite: VAH − VAL ≥ 3 × Taker-Rundreise (2 × 0,09 % des Preises) und ≥ 1,5 × ATR(14) der 1-h-Kerzen.
- Randzone: Rand ± 15 % der Breite.
- Bruch: zwei 15-m-Schlüsse in Folge jenseits der äußeren Randzone, mit Delta in Bruchrichtung. Danach 24 h kein
  Range-Modus, damit das Profil ganz aus Daten nach dem Bruch besteht.
- Offene Planfrage 24 h oder Sessions: festgelegt auf **24 h**. Sessions werden nicht zusätzlich getestet, denn jeder
  weitere Test erhöht die Zahl der Versuche.

## 4. Setups (Long am unteren Rand, Short am oberen, spiegelbildlich)

z-Werte sind rollierend über die letzten 288 5-m-Kerzen (mindestens 200), ohne die aktuelle Kerze.
ATR(5m) = Mittel der letzten 14 True Ranges.

| Setup | Auslöser (Schluss der 5-m-Kerze) | Stop |
|---|---|---|
| A Sweep + Reclaim | Tief ≥ 0,02 % unter VAL, Verkaufsvolumen-z ≥ 2. Schluss wieder ≥ VAL mit positivem Delta, in derselben oder der nächsten Kerze | Sweep-Extrem − 2 Ticks |
| B Absorption | Tief in der Randzone, Delta-z ≤ −2, Kerze fällt höchstens 0,1 × ATR(5m) (Eröffnung − Schluss) | Tief − 0,1 × ATR(5m) |
| C Divergenz + Stack | Neues Tief in der Randzone unter allen Tiefs der letzten Stunde, CVD höher als beim alten Tief. Dann binnen 1 h eine danach beginnende 30-m-Kerze mit ≥ 3 gestapelten Kauf-Imbalances (Kauf(p) ≥ 3 × Verkauf(p−1); ist die Gegenseite 0, zählt die Stufe nur ab mittlerem Zellvolumen der Kerze); Signal an deren Schluss | tiefster Punkt seit Divergenz − 2 Ticks |
| Basis | erste Berührung der Randzone, die Kerze davor lag ganz darüber | Kerzentief − 2 Ticks |

4.5 **Abweichung vom Plan:** Der Stop liegt mindestens 0,2 % vom Einstieg entfernt. Bei engeren Stops fressen die
Kosten mehr als 0,6 R, dann misst der Test nur noch Gebühren.

Gemeinsam für alle Setups:
- Ziel 1 = POC, Ziel 2 = gegenüberliegender Rand. Liegt der POC nicht vor dem Einstieg, gibt es keinen Trade
  (`ziel_hinter_einstieg`).
- 50 % an Ziel 1, danach Stop auf Einstand, Rest an Ziel 2.
- Zeit-Stop nach 4 h. Je Setup höchstens eine Position.
- Ziele brauchen einen Handel durch den Preis. Treffen Stop und Ziel in derselben Minute, gilt der Stop.
- Der Makro-Filter aus dem Plan entfällt, weil er optional war.

## 5. Ausführung und Kosten

- **Taker (gewertet):** Markt zur Eröffnung der Minute nach dem Signal.
- **Maker (nur berichtet):** Limit am Rand (A, Basis), am Absorptions-Level + 1 Tick (B) bzw. am Schluss der
  Stack-Kerze (C). Gefüllt nur bei Durchhandel in der ersten Minute, sonst `maker_verpasst`. Steht die Eröffnung schon am oder jenseits des Limits, ist es keine Maker-Füllung (`maker_sofort_ausfuehrbar`). Die Füllquote wird berichtet.
- Kosten wie S42 (Bitunix):
  - Einstieg: Taker 0,06 % + 0,03 % Schlupf, Maker 0,02 %.
  - Ausstieg: Ziel 0,02 %, Stop und Einstand 0,11 %, Zeit 0,09 %.
- Funding aus den Binance-Monatsdateien.

## 6. Hürden (Taker, je Setup)

**Training 2020–2022, alle Hürden zugleich:**
- n ≥ 100
- Netto ≥ +0,15 R je Trade, Bootstrap-Untergrenze 95 % (Block = Woche) > 0
- Profit-Faktor ≥ 1,3, Median-MAE < 0,4 R
- Netto mit doppelten Kosten > 0
- Vorteil gegen die Basis > 0 mit Permutationstest, Holm über 3 Setups, p < 0,05
- Mindestens 2 Jahre positiv (bei 3 Jahren mit Trades: 2 von 3), Leave-one-year-out > 0

Max. Drawdown wird nur berichtet. Die Plan-Schwelle von 12 R gilt für 150 Vorwärts-Signale, nicht für drei Jahre.

**Validierung 2023–2024**, nur für bestandene Setups:
- n ≥ 30
- Netto ≥ +0,15 R, Bootstrap > 0
- Vorteil gegen die Basis > 0
- Doppelte Kosten > 0

**Zusätzlich berichtet (keine Hürde):** Anteil der 30-m-Kerzen mit Stack (zeigt, ob C überhaupt filtert), Anteil verbreiterter Stops, Maker-Füllquote, Anteil Zeit mit aktiver Range. Der Permutationstest beachtet keine zeitliche Häufung, sein p ist eher zu klein; Holm zählt nur die 3 Setups dieser Studie.

**Ungültig:** Fehlen mehr als 1 % der Minuten, ist der Lauf ungültig.

**Danach:** Ein Setup, das beides besteht, geht in den Vorwärts-Papierlauf auf Live-Daten. Das ist Plan Phase 2/3,
dort kommen auch Orderbuch, Nachlegen und echte Warteschlange dazu. Besteht keins, ist S47 als Rückblick beendet. Uzis
Plan läuft dann nur noch vorwärts weiter, wenn er das will.

## 7. Lauf

```
python -m src.research_lab.studies.s47 count --daten ~/tim-research/data/s42 --funding ~/tim-research/data/s42/funding --out s47_count.json
python -m src.research_lab.studies.s47 train --daten … --funding … --out s47_train.json
python -m src.research_lab.studies.s47 valid --daten … --funding … --train-result s47_train.json --out s47_valid.json
```

## Ergebnis Training 2020–2022 (07.12.2026, Code dfceb62, PS5; nach dem Einfrieren angehängt)

**Kein Setup bestanden, Validierung 2023–24 nicht geöffnet.** Minuten vorhanden 99,99 %, keine fehlenden Tage.

| Setup | n | Netto R | Brutto R | Kosten R | PF | Vorteil vs. Basis | Holm p |
|---|---|---|---|---|---|---|---|
| Basis | 259 | −0,89 | −0,09 | 0,81 | 0,32 | – | – |
| A Sweep + Reclaim | 35 | −0,55 | −0,12 | 0,43 | 0,32 | +0,34 | 0,38 |
| B Absorption | 3 | −0,62 | −0,17 | 0,45 | 0,00 | +0,27 | 0,64 |
| C Divergenz + Stack | 8 | −0,84 | −0,35 | 0,50 | 0,15 | +0,06 | 0,64 |

Maker-Füllquote 0–8 %. Kein Setup erreicht n ≥ 100, alle sind auch brutto negativ.

**Befund zur Range-Regel (beschreibend, keine Hürde):**
- Der Range-Modus war nur **2,5 %** der Zeit aktiv. Breite und Mindestbreite hielten zu 87 %.
- Die Bruchregel (zwei 15-m-Schlüsse jenseits der Randzone mit Delta, danach 24 h Pause) schaltete die Range **95 %**
  der Zeit ab. Mit dieser Festlegung testet S47 die Idee also kaum.
- Bei der Basis wurde der Stop in 73 % der Fälle auf 0,2 % verbreitert. Die Kosten liegen damit bei 0,8 R je Trade.

Folge: S47 ist beendet. Jede geänderte Bruchregel wäre ein neuer Test (S47b) auf bereits gesehenen Trainingsjahren und
zählt als zusätzlicher Versuch.
