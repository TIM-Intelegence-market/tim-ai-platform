# S63 – 8-Quellen-Regel gegen Market read und Zufall (Präregistrierung)

| Feld | Wert |
|---|---|
| Stand | 27.12.2026, **Version 0.4, beendet: KEIN URTEIL.** Zähllauf verfehlt das Gate (Arm A 0 und 1, Arm B 63 und 21 Fälle), nie eingefroren, kein Ergebnis gerechnet. Bericht: `../berichte/S63_ACHT_QUELLEN.md`. 0.2 → 0.3: 15 Funde des `studien-pruefer` eingearbeitet. 0.3 → 0.4: Klarstellungen aus Bau und Code-Prüfung, siehe Abschnitt 13 |
| Auftrag | Uzi 26.12.2026: Testplan für die neue 8-Quellen-Regel gegen Market read und Zufall, nach TIMs Forschungsprotokoll, Training 2020–2023, Validierung 2024, Holdout ab 2025 gesperrt, so genau, dass Codex ihn ohne Rückfragen umsetzen kann |
| Protokoll | `../PROTOKOLL.md` 1.3. Abweichung nur für diese Studie: Training bis 2023-12-31 statt 2022-12-31, Validierung nur 2024 (Uzis Teilung, wie S55). Das macht 2023 zum Trainingsjahr und die Validierung kürzer; der Bericht nennt es als Lockerung. `protocol.py` und `split_of` bleiben unverändert und werden für die Teilung **nicht** benutzt |
| Register | Eigene Familie mit 2 Hypothesen, nicht in `REGISTER.jsonl` (wie S34–S61) |
| Freigabe | „go s63“ von Uzi deckt Abschnitt 11, Schritte 1–8. Daten ab 2025, Papier-Trades, Echtgeld und Live-Änderungen sind nicht enthalten |

Mit **[Setzung]** markierte Werte stehen nicht im Regelentwurf. Sie wurden hier vor jedem Ergebnis festgelegt und werden
nicht optimiert. Zeiten in diesem Dokument sind UTC, weil die Börsendaten so gestempelt sind.

## 1. Frage und Grenzen

**H1:** Verdient die 8-Quellen-Regel an den Rändern einer Balance nach Kosten Geld, und mehr als Zufall?
**H2:** Verdient sie je Trade mehr als dieselben Einstiege mit dem Urteil von Market read?

Beide Regeln bekommen denselben Einstieg, Stop, Ausstieg und dieselben Kosten (Abschnitt 5). Sie unterscheiden sich
nur im Urteil über die Richtung. Sonst würde ein anderer Stop statt des Urteils verglichen.

**Was der Test nicht beantwortet:** Drei der acht Quellen (Orderbuch, Optionen, Gruppe) haben hier keine Stimme (Abschnitt 3).
Geprüft wird der historisch rekonstruierbare Teil der Regel. Ein Urteil gilt nicht für die volle Live-Regel.
Es gilt nur für BTCUSDT-Perp, nur für Balance-Phasen und nur für die Setzungen hier. Die Jahre 2020–2024 wurden in vielen
TIM-Studien benutzt: Bestehen heißt höchstens „Kandidat“, nie „Vorteil bewiesen“.

**Nicht-Ziele:** keine Schwellensuche, keine anderen Coins, keine Gewichtung der Quellen, keine Live-Änderung, kein Eingriff
in `market_desk.py`, `usd_context.py` oder `chart_live.py`.

## 2. Zeiträume

| Zweck | Signale von (einschl.) | bis (ausschl.) |
|---|---|---|
| Vorlauf, keine Signale | 2020-01-01 | 2020-10-01 |
| Training | 2020-10-01 | 2024-01-01 |
| Validierung | 2024-01-01 | 2025-01-01 |
| Holdout | 2025-01-01 | gesperrt |

Warum Oktober 2020: Open Interest beginnt im Archiv erst am 2020-09-01, und EMA 200 auf 4h sowie die Tagesstruktur brauchen
Vorlauf. Ein früherer Start würde zwei verschiedene Regeln mischen. Es zählt die Abschnittsregel 3.2
(`stats.inference.section_trades`): Trades, die am Abschnittsende offen sind, zählen nicht und werden berichtet.

**Holdout-Sperre:** Jeder Lader weist Dateinamen und Zeilen ab 2025-01-01 00:00 vor dem Verarbeiten ab. Abfragen an APIs
tragen ein festes Enddatum 2024-12-31. Es gibt keinen Schalter dafür.

## 3. Die 38 Werte: was es in alten Daten gibt

Geprüft am 26.12.2026: Dateiliste auf dem Mac, Verzeichnis des Binance-Archivs, je eine Probeabfrage bei Yahoo (Dollar-Index, QQQ, SPY,
2020–2024) und Coin Metrics (Januar 2020). Es wurden keine Ergebnisse berechnet.

- **V** = vorhanden, Rohdaten liegen auf dem Mac
- **L** = im öffentlichen Archiv vorhanden, muss geladen werden
- **E** = nur Ersatz (Tageswert oder Näherung)
- **–** = keine brauchbare Historie für 2020–2024 gefunden

| Nr | Quelle | Wert | Daten | Stimme im Test |
|---|---|---|---|---|
| 1–5 | Struktur | 15m, 30m, 1h, 4h, 1D | V (30m aus 15m) | ja |
| 6–7 | Struktur | EMA 200 1h, EMA 200 4h | V | ja |
| 8 | Auktion | Range | V (Volumen aus 1m-Kerzen verteilt) | ja |
| 9 | Auktion | Wertzone heute | V (ebenso) | ja |
| 10 | Auktion | Wertzone gestern | V (ebenso) | nein, laut Regel nur Vergleich |
| 11 | Auktion | Offener POC | V (ebenso) | ja |
| 12–13 | Auktion | Tages-VWAP, Wochen-VWAP | V (aus 1m-Kerzen) | ja |
| 14 | Orderflow | Kaufzonen | L (aggTrades, rund 30 GB Durchlauf) | ja |
| 15 | Orderflow | Verkaufszone | L (ebenso) | nein, laut Regel nur Vergleich |
| 16–17 | Orderflow | CVD Perp, CVD Spot, 3 Tage | V | ja |
| 18 | Orderflow | Letzter Schub | V | ja |
| 19 | Orderflow | Absorption | V (Delta je 1h-Kerze) | ja |
| 20–22 | Orderbuch | drei Kaufwände | – (`bookDepth` ab 2023-01-01 nur in groben Prozentbändern, keine Wände) | nein |
| 23 | Positionierung | Open Interest | L (`metrics` ab 2020-09-01) | ja |
| 24 | Positionierung | Funding | V | ja |
| 25 | Positionierung | Liquidationen | – (kein Ordner im Binance-Archiv) | nein, auch laut Regel nie |
| 26 | Positionierung | Cluster (Modell) | – (Modell, keine gespeicherte Historie; bewusst nicht nachgebaut) | nein |
| 27–30 | Optionen | Call-Wand, Put-Wand, Gamma-Flip, Max Pain | – (Open Interest je Strike fehlt) | nein, auch laut Regel nie |
| 31 | Optionen | Erwartete Spanne | E (aus Optionstrades ableitbar) | nein, laut Regel nie |
| 32 | Makro | USDT-Dominanz | E (Coin Metrics, Tageswert, anderer Coin-Korb) | ja |
| 33 | Makro | Dollar-Index | E (Yahoo, Tageswert, nur Handelstage) | ja |
| 34–35 | Makro | Nasdaq (QQQ), S&P 500 (SPY) | E (Yahoo, Tageswert; die Binance-Perps gibt es dort erst ab 2026-04) | ja |
| 36–38 | Gruppe | Mentor-Stimme, zweite Gruppenstimme, Stimmung | – (keine datierte Historie bekannt) | nein |

**Summe:** V 18, L 3, E 5, – 12. Also **26 von 38** mit Historie, davon 5 nur als Ersatz.
**Mit Stimme im Test: 23** (die 26 ohne Nr. 10, 15 und 31). Stimmberechtigte Quellen: Struktur, Auktion, Orderflow,
Positionierung, Makro.

**Umgang mit fehlenden Quellen:** Eine Quelle ohne Daten stimmt Neutral. Die Schwelle bleibt bei 3 Quellen Vorsprung, wie im
Entwurf. Sie wird nicht auf 2 gesenkt, auch wenn dadurch zu wenige Fälle übrig bleiben. Der Test ist damit strenger als live.
**Vorab erkannte Spannung:** Am unteren Rand liegt der Kurs oft unter VWAP und EMA. Diese Werte stimmen dann Short, während der
Einstieg Long wäre. Wenige Fälle sind deshalb wahrscheinlich. Darüber entscheidet der blinde Zähllauf.

## 4. Daten

Ablage außerhalb des Repos: `~/Documents/TIM/s63-data` (Option `--data`). Vorhandene Ordner anderer Studien nur lesen.

| Name | Quelle | Zeitraum | Laden mit |
|---|---|---|---|
| K1 | Binance USD-M Klines BTCUSDT 1m, 15m, 1h, 4h, 1d, Monatsdateien | 2020-01 bis 2024-12 | `ArchiveStore` |
| KS | Binance Spot Klines BTCUSDT 1h | 2020-01 bis 2024-12 | `ArchiveStore` |
| FR | Binance USD-M `fundingRate` BTCUSDT | 2020-01 bis 2024-12 | `ArchiveStore` |
| OI | Binance USD-M `daily/metrics` BTCUSDT, Spalte `sum_open_interest` | 2020-09-01 bis 2024-12-31 | `ArchiveStore`, `MetricsRef` |
| GO | große Marktorders aus Binance USD-M `daily/aggTrades` BTCUSDT | 2020-09-28 bis 2024-12-31 | eigener Lader, Abschnitt 4.1 |
| UD | Coin Metrics `CapMrktEstUSD`, Reihe `CM_USDT_DOMINANCE` | 2019-06-22 bis 2024-12-31 | `influence/dominance.py`: `fetch_history`, `load_history` |
| MA | Yahoo Chart-Endpunkt `DX-Y.NYB`, `QQQ`, `SPY`, `interval=1d`, `period1=1577836800`, `period2=1735603200`, Feld `quote.close` | 2020-01-02 bis 2024-12-30 | eigener Lader |

Jede Datei wird mit SHA-256 im Manifest festgehalten; die Binance-Dateien zusätzlich gegen `.CHECKSUM`. Fällt MA, UD oder GO dauerhaft aus: Lauf
abbrechen mit `DATA_UNAVAILABLE`, keine Ersatzquelle suchen. Yahoo ist eine inoffizielle Quelle; Coin Metrics kann alte Werte später
ändern. Beides steht im Bericht.

### 4.1 Große Marktorders (GO)
Je Tag die ZIP laden, Prüfsumme prüfen, mit `s40_daten.iter_aggtrades` streamen, dann die ZIP verwerfen. Aufeinanderfolgende Zeilen
mit gleicher Millisekunde und gleicher Seite sind eine Order (wie `perp_flow`: Menge und Preis × Menge addieren). Behalten, wenn
Preis × Menge ≥ 100.000 USD; je Tag höchstens die 2.000 größten (nach USD). Speichern: `ts_ms, preis, menge, seite` als gzip-CSV
je Tag plus Statusdatei. Fertige Tage werden bei Neustart übersprungen. Die 2.000er-Grenze wird erst am Tagesende entschieden und
würde für den laufenden Tag Zukunft enthalten. Deshalb **alle** Orders ab 100.000 USD speichern und die Grenze erst beim
Lesen anwenden: erst je UTC-Tag die 2.000 größten der Orders mit `ts_ms + 2000 ≤ t`, dann das 48-h-Fenster aus Abschnitt 6.
Der Lader ruft `s40_daten.check_day` auf und weist zusätzlich jede Zeile ab 2025-01-01 ab; `iter_aggtrades` prüft das nicht selbst.

### 4.2 Datenreife
Abbruch der Studie vor dem Zähllauf, wenn in Training oder Validierung mehr als 1 % der 1h- oder 1m-Kerzen von K1 oder der 1h-Kerzen von KS
fehlen, mehr als 2 % der OI-Tage oder mehr als 2 % der GO-Tage fehlen, oder eine der Reihen UD, QQQ, SPY, DX-Y.NYB in einem Kalenderjahr weniger als 240 Werte hat.
Kerzenlücken werden nie gefüllt. Fehlt unter den letzten 15 1h-Perp-Kerzen bis `i` eine: kein Setup, gezählt. Lücken weiter hinten: CVD, Tages- und Wochen-VWAP und Wertzone heute stimmen bei jeder fehlenden Kerze
in ihrem Zeitraum 0 („fehlt“); Struktur und EMA rechnen mit den vorhandenen Kerzen. Arm B nutzt `build` unverändert. Die Zahl der Setups mit Lücke im 500-Kerzen-Fenster wird berichtet.

## 5. Gemeinsamer Rahmen: Zone, Einstieg, Stop, Ziel

**Zeitformate (falsche Einheiten ergeben teils still eine 0):**
- UTC-Millisekunden (int): `ArchiveStore`, Engine, OI, FR, GO-Dateien.
- Epoch-Sekunden: alles in `model` (`candles.time`, `oi.points`, `cvd`, `footprint.bars.time`, `volume_profile.start/end`) und die Orders für `bubble_sum.clusters`, also `(ts_ms/1000, preis, menge, seite)`.
- `datetime` mit `tzinfo=UTC`: `now` für `build`; `open_time` der Kerzen-Dicts (`open_time, open, high, low, close`) für `market_structure` und `session_map.structure`.
- Schluss einer Kerze = Öffnung + Intervall, nicht `close_time` von Binance (1 ms früher).

**Abschnitte:** Training und Validierung sind getrennte Läufe. `run_backtest` und `random_entry_pvalue` bekommen `interval_ms=3_600_000` sowie `start_ms` und `end_ms` aus Abschnitt 2.
Kerzen vor `start_ms` sind nur Vorlauf, Kerzen ab `end_ms` werden vorher entfernt. Ein Setup gehört zum Abschnitt der Öffnungszeit von `i`. Danach `section_trades(trades, start_ms, end_ms)`.

Gerechnet wird auf geschlossenen 1h-Perp-Kerzen. `i` = Signalkerze, `t` = ihr Schlusszeitpunkt (Öffnung + 3.600 s), `C` = ihr Schluss,
`D` = UTC-Tag ihrer **Öffnung**. Alles Wissen endet bei `t`.

**Tagesprofil:** aus 1m-Perp-Kerzen. Volumen und Taker-Kaufvolumen jeder Kerze gleichmäßig auf alle 5-USD-Stufen
`floor(low/5)*5 … floor(high/5)*5` verteilen. Zeilen `[bucket, stufe, volumen − käufe, käufe]` an
`footprint_data.profile_from_rows(rows, tick=5.0, bins=40)` geben. Dazu `label` (TT.MM.), `start`, `end` (Epoch-Sekunden), `running`, `complete`.
Ein vergangener Tag ist `complete` ab 1.426 von 1.440 Minutenkerzen. Übergeben werden höchstens die 14 Tage vor `D` plus `D` bis `t`
(`running=True, complete=False`, auch um 24 Uhr). Ist einer der zwei Tage vor `D` nicht `complete`: kein Setup an Tag `D`, gezählt.

**Range:** `market_desk.build(...)` mit dem Modell aus Abschnitt 7. Nur bei `auction.state == "balance"` gibt es eine Range: `val`, `poc`, `vah` aus
`auction.range`. Sie hängt nur von fertigen Tagen ab und ist an Tag `D` konstant. Sonst kein Setup.

**Auslöser Long** (Short spiegelbildlich an `vah`): Kerze `j` hat `low < val`, und Kerze `j−1` schloss bei `≥ val`. Schließt `j` über `val`: `i = j`.
Sonst schließt `j+1` über `val`: `i = j+1`. Sonst kein Setup bis zum nächsten neuen Bruch. `j` und `i` müssen an Tag `D` öffnen; `j−1` darf am Vortag
liegen und wird mit dem `val` von `D` verglichen. **[Setzung: „2 Kerzen“ = 1h, Bruchkerze ist die erste]**

**Zone:** Long nur bei `C ≤ val × 1,005`, Short nur bei `C ≥ vah × 0,995`. **[Setzung]** Der Entwurf bildet Zonen auch aus Orderbuch-,
Options- und Gruppenmarken. Die fehlen historisch, deshalb ist die Zone hier der Range-Rand mit fester Breite.

**Stop** `S`: Long = tiefstes Tief der Kerzen `j…i` − 0,25 × ATR14; Short = höchstes Hoch + 0,25 × ATR14. ATR = `backtest.indicators.atr` auf 1h bei `i`.
**[Setzung]** **Ziel** `T`: `target` des passenden Plans aus `desk["plans"]` (`fail_down` = Long, `fail_up` = Short), also die Mitte oder bei zu kurzem
Weg der Gegenrand. Fehlt es: kein Setup.

**Rechnung (doppeltes Risiko nach Gebühren und Slippage; Funding zählt erst im Ergebnis [Setzung]):** Gewinn `G = |T − C| − 0,0016·C`, Verlust `L = |C − S| + 0,0018·C`. Setup nur bei `G ≥ 2·L`. Der Stop wird
nicht enger gesetzt, um die Rechnung zu erfüllen.

**Einmal je Bewegung:** Je Tag `D` und Rand zählt nur das erste Setup, das alle Bedingungen dieses Abschnitts erfüllt. Diese Liste entsteht **ohne** Blick auf
ein Urteil und ist für alle Arme gleich. Gibt eine Kerze Long und Short zugleich, zählt keines, und kein Rand gilt als verbraucht.

**Ausführung** mit `backtest.engine.run_backtest`, je Arm ein Lauf: `Signal(side, stop=S, target_r=|T−C|/|C−S|, time_stop_bars=96)`,
`atr_at_signal=random_entry.atr_at_signal`, `gap_entry_as_loss=True`, `funding` = FR, `costs=BASE_COSTS`. Einstieg zur nächsten Eröffnung, Stop vor Ziel in derselben Kerze,
höchstens eine offene Position je Arm. Das Ziel wird so vom echten Einstieg aus in R gesetzt und kann um die Differenz zwischen `C` und Eröffnung neben `T` liegen;
das ist gewollt. **[Setzung: Zeitgrenze 96 h]**

## 6. Arm A: 8-Quellen-Regel

Alle Werte nur für Kerzen `i` mit Setup berechnen. +1 = Long, −1 = Short, 0 = Neutral. Kerzen anderer Zeitebenen zählen nur, wenn ihr Schluss ≤ `t` ist.
Fenster: die letzten 500 geschlossenen Kerzen je Ebene, bei 1D alle seit 2020-01-01. **[Setzung]**

**Struktur**
- 15m, 30m, 4h, 1D: `chart_live.market_structure(candles, tf)["trend"]`: UP +1, DOWN −1, None 0. 30m aus je zwei 15m-Kerzen.
- 1h: `a` = dasselbe auf 1h. `b` = `price_read.structure` aus dem Market-read-Modell, nur wenn `price_read.tf == "1h"`, sonst 0. Widersprechen sich `a` und `b`: 0. Sonst `a`.
- EMA 200 1h und 4h: `market_desk._ema` über die Schlusskurse des Fensters. `C` darüber +1, darunter −1, gleich 0.

**Auktion**
- Range: `C ≤ val × 1,005` → +1, `C ≥ vah × 0,995` → −1, sonst 0. An einem Setup stimmt dieser Wert immer für die Richtung des Setups.
- Wertzone heute: laufendes Profil von `D` gegen das Profil des Vortags. `val` und `vah` beide höher +1, beide tiefer −1, sonst 0. Weniger als 4 volle Stunden an `D`: 0. **[Setzung]**
- Offener POC: `poc_mid` der fertigen Tage 2 bis 14 Tage vor `D` (gestern zählt wie im Chart nicht). Offen, wenn seit dem Ende jenes Tages bis `t` keine 1m-Kerze
  `low < poc + step` und `high ≥ poc` hatte (`poc` = Unterkante der Zeile, wie im Chart). Fehlende Minutenkerzen zählen nicht als Berührung. Abstand und Richtung gelten ab `poc_mid`. Der dem Kurs nächste offene POC innerhalb 15 %: über `C` +1, unter `C` −1. Keiner: 0.
- Tages-VWAP ab 00:00 von `D`, Wochen-VWAP ab Montag 00:00 der Woche von `D`: Summe((h+l+c)/3 × Volumen) / Summe(Volumen) der 1m-Kerzen bis `t`. `C` darüber +1, darunter −1.

**Orderflow**
- Kaufzonen: `bubble_sum.clusters(orders)` mit unveränderten Konstanten auf GO, `t − 48 h ≤ Zeit` und `Zeit + 2 s ≤ t`. `K` = Summe `quantity` mit `side` +1, `V` = mit −1. `K > 2V` → +1, `V > 2K` → −1, sonst 0. Beide 0: 0. **[Setzung: Spiegelregel und 48 h]**
- CVD Perp und CVD Spot: Summe von `2 × Taker-Käufe − Volumen` der letzten 72 geschlossenen 1h-Kerzen. > 0 → +1, < 0 → −1. Fehlt eine Kerze: 0.
- Letzter Schub: `desk["flow"]`: `move_pct` und `cvd_btc` beide > 0 → +1, beide < 0 → −1, sonst oder `None` 0.
- Absorption: jüngster Eintrag in `desk["absorptions"]` (letzte 96 Kerzen): `selling` (Verkäufer aufgefangen) +1, `buying` −1, keiner 0. **[Setzung der Richtung]**

**Positionierung [Setzungen, der Entwurf nennt nur die neutralen Fälle]**
- Open Interest: relative Änderung über 24 h. Stand bei `x` = letzter Schnappschuss mit Stempel ≤ `x − 5 min`, höchstens 15 min älter als das. Betrag < 1 % → 0. Sonst Vorzeichen von `C − C(t − 24 h)`,
  wie die Lesart von Market read (`_FLOW_VOTE`: neue Positionen und Schließungen zählen beide in Richtung der Bewegung).
- Funding: letzte Rate mit Stempel ≤ `t`. ≥ +0,03 % → −1 (Longs überladen), ≤ −0,01 % → +1, sonst 0. Mitte ist der Normalwert 0,01 %.

**Makro**
- Tageswert des Datums `d` gilt als bekannt ab `d + 1 Tag, 00:00` und stimmt nur bis `d + 2 Tage, 00:00` (ausschließlich); danach 0. `t` ist der maßgebliche Zeitpunkt. Änderung = Wert von `d` gegen den vorigen vorhandenen Wert, höchstens 5 Tage davor.
  USDT-Dominanz: Anteil an beiden Tagen nur über die Coins des Korbs rechnen, die an **beiden** Tagen einen Wert haben (`dominance.basket`, `parse_caps`), sonst springt der Anteil durch neue Coins. Wann Coin Metrics einen Tageswert genau
  veröffentlichte, ist ungeprüft; der Wert selbst beruht nur auf Kursen bis `d + 1` 00:00 und war live messbar.
  Am Sonntag und Montag stimmen Dollar-Index, QQQ und SPY deshalb 0. Yahoo-Zeilen ohne Schlusskurs weglassen; Datum in New Yorker Zeit.
- USDT-Dominanz: relativ ≥ +0,8 % → −1, ≤ −0,8 % → +1. Dollar-Index: ≥ +0,2 % → −1, ≤ −0,2 % → +1. QQQ und SPY je einzeln: ≥ +0,5 % → +1, ≤ −0,5 % → −1.

**Orderbuch, Optionen, Gruppe:** immer 0. Ebenso die Werte 10, 15, 25 und 26.

**Quelle:** Anzahl +1 minus Anzahl −1 ihrer Werte ≥ 2 → Long, ≤ −2 → Short, sonst Neutral.
**Urteil:** Long-Quellen minus Short-Quellen ≥ 3 → Long, ≤ −3 → Short, sonst kein Trade.
**Arm A handelt** ein Setup, wenn das Urteil dessen Richtung hat.

## 7. Arm B: Market read

Aufruf mit dem unveränderten Code: `desk = market_desk.build(model, htf_4h, gamma=None, mood=None, now=t − 1 s, usd=usd)`, dann `v = market_desk.verdict(desk)`.
**Arm B handelt** ein Setup, wenn `v["trade"]["side"]` dessen Richtung ist. Bei neutraler Neigung wählt `verdict` selbst den näheren Rand. Das ist Market reads eigene Regel und bleibt so.

| Feld in `model` | Inhalt |
|---|---|
| `symbol`, `last` | `"BTCUSDT"`, `C` |
| `candles` | letzte 500 1h-Kerzen bis `i`: `time` (Öffnung, s), `open`, `high`, `low`, `close`, `volume`, `closed=True` |
| `volume_profile` | Tagesprofile aus Abschnitt 5 |
| `oi` | `points` = `[[x, OI], …]` je volle Stunde `x ≤ t` der letzten 500 h nach der Regel für Open Interest in Abschnitt 6, fehlende weglassen; `stale` = letzter Punkt älter als 2 h |
| `cvd` | `perp`, `spot`: `[[Öffnung, laufende Summe Delta], …]` über dieselben 500 Kerzen |
| `footprint` | `{"step": None, "bars": [{"time", "delta", "total", "levels": [], "stacked": []}, …]}` aus K1 1h |
| `liquidations`, `drawings`, `tpo`, `funding` | weglassen, gehen nicht ins Urteil ein |

- `htf_4h` = `session_map.structure(...)["state"]` auf 4h-Kerzen (`complete=True`), wie im Live-Server.
- `usd` = `{"status": "OK", "rows": [], "vote": x}`. `x` nach der Regel in `usd_context.build`: Stimmen USDT-Dominanz und Dollar-Index wie Abschnitt 6; Aktien **eine** Stimme aus dem Mittel der
  QQQ- und SPY-Änderung (±0,5 %, sonst 0; fehlt eine, die andere allein). Summe mindestens 2 im Betrag → Vorzeichen; sonst die USDT-Stimme, wenn die Summe ihr gleich ist; sonst 0.

Dass dieser Datenvertrag für `build` und `verdict` reicht, wurde am 26.12.2026 nur mit künstlichen Kursen geprüft.

**Abweichungen vom Live-Stand:** Profile aus Minutenkerzen statt Trades, Makro als Tageswert statt 24-h-Änderung. Beides trifft A und B gleich.

## 8. Vergleich mit Zufall

- **Z1, zufälliger Einstieg (Protokoll 7.1):** `random_entry_pvalue` mit den Trades von Arm A des Abschnitts, `runs=10_000`, `seed=6301` (Training) bzw. `6302` (Validierung), Kosten und Funding wie Arm A.
- **Z2, zufälliges Urteil:** Alle Setups des Abschnitts einzeln mit `simulate_trade_detail` rechnen, ohne Positionssperre: `risk = |C − S|`, `target_r = |T − C| / |C − S|`, `max_bars = 96`. Kerzen am Abschnittsende abschneiden;
  Ergebnisse `None` und `end` weglassen, bevor gezählt wird (`gap` zählt). Die Setups von Arm A werden **ebenso** gerechnet. Je Richtung die Setups nach Zeit ordnen und die Auswahl von Arm A (genommen ja/nein) zyklisch verschieben. Das erhält Serien im Urteil, die
  freies Ziehen zerreißen würde. 10.000-mal je Richtung eine Verschiebung `rng.randrange(n)` ziehen, erst Long, dann Short, `rng = random.Random(6303)` bzw. `6304`. `p = (1 + Anzahl(Mittel ≥ Mittel von A)) / 10.001`.
- **p von H1 = das größere der beiden p.** Z1 prüft, ob Rahmen und Urteil zusammen etwas taugen. Z2 prüft, ob das Urteil selbst etwas beiträgt.
- **p von H2:** Block-Bootstrap über alle Kalendermonate des Abschnitts (auch leere), 10.000 Ziehungen, `seed=6305` bzw. `6306`. Je Ziehung Mittel netto R von A minus Mittel von B, Trades nach Monat des Signals, beide Arme aus denselben
  gezogenen Monaten. Ziehungen, in denen ein Arm leer ist, zählen als ≤ 0. `p = (1 + Anzahl(Differenz ≤ 0)) / 10.001`.
- **Mehrfachtest:** Holm über H1 und H2 (`stats.inference.holm`, m = 2, α = 0,05) in jedem Abschnitt. m sinkt nie; eine nicht in die Validierung mitgenommene Hypothese geht mit p = 1 ein. Alles andere ist beschreibend und kann nichts bestehen.

## 9. Bestehen (vorab)

**Gate, ergebnisblind** (`count`): Arm A und Arm B je mindestens **60** Setups im Training und **30** in der Validierung (Puffer, weil Positionssperre und Abschnittsregel später Trades wegnehmen). Sonst **KEIN URTEIL**, Studie endet, `evaluate` verweigert den Lauf.
Die Schwelle 3, die Zone und die 2R-Rechnung werden danach **nicht** gelockert; das wäre eine neue Studie mit neuem Auftrag. Der Bericht nennt zur Einordnung auch, wie viele Setups
ein Vorsprung von 1 und 2 Quellen hätte.

**Training bestanden für H1**, wenn alles gilt:
1. ≥ 50 gezählte Trades in Arm A (nach Positionssperre und Abschnittsregel; darunter KEIN URTEIL)
2. Mittel netto > 0 R, Profitfaktor > 1,1 und Mittel > 0 R mit `STRESS_COSTS` bei gleichen Signalen
3. Holm bestätigt H1
4. unteres Ende des 90-%-Intervalls aus `month_block_bootstrap_ci(level=0.90, seed=6307)` > 0
5. `year_stability` erfüllt (mindestens 60 % der Jahre mit ≥ 5 Trades positiv)
6. größter Rückgang: `metrics.summarize(...).max_drawdown_pct ≤ protocol.MAX_DRAWDOWN_LIMIT` (0,20 als Anteil, 1 % Risiko je Trade)

**Training bestanden für H2:** ≥ 50 Trades in beiden Armen, Differenz > 0, Holm bestätigt H2.

**Validierung 2024**, einmal und nur, wenn H1 im Training bestanden hat: H1 mit ≥ 25 Trades (halbe Trainingszahl, Protokoll 8) und Punkten 2, 3 und 6.
H2 nur, wenn sie im Training bestand: ≥ 25 Trades in beiden Armen, Differenz > 0, Holm bestätigt H2. Verfehlt nur Arm B die Mindestzahl: H2 KEIN URTEIL, H1 zählt normal.
Mit 25 bis 40 Trades ist 2024 schwach: ein Durchfallen kann Zufall sein, wird aber trotzdem als durchgefallen gewertet.

| Ergebnis | Urteil im Bericht |
|---|---|
| Gate oder Mindestzahl verfehlt | KEIN URTEIL |
| H1 fällt im Training oder 2024 durch | VERWORFEN |
| nur H1 besteht beide Abschnitte | besser als Zufall, **nicht** nachweisbar besser als Market read |
| H1 und H2 bestehen beide Abschnitte | KANDIDAT (kein Beweis, nichts live) |

Verworfen heißt: auf 2020–2024 nicht mit anderen Schwellen, Zonen oder Stops wiederholen.

## 10. Umsetzung für Codex

**Neue Dateien, sonst nichts ändern:** `src/research_lab/studies/s63_daten.py` (Laden, Datenreife), `src/research_lab/studies/s63.py` (Rahmen, Stimmen, Arme, Zählen, Auswerten),
`tests/test_research_lab_s63.py`, `tests/test_research_lab_s63_daten.py`. Alle Zahlen dieses Dokuments als benannte Konstanten oben in `s63.py`. Vorhandene Funktionen wie oben importieren, nicht kopieren. Keine neue Abhängigkeit.

```
python -m src.research_lab.studies.s63_daten laden      --data DIR   # fortsetzbar
python -m src.research_lab.studies.s63_daten datenreife --data DIR --out datenreife.json
python -m src.research_lab.studies.s63 count    --data DIR --out count.json
python -m src.research_lab.studies.s63 evaluate --data DIR --abschnitt training    --count count.json --out training.json
python -m src.research_lab.studies.s63 evaluate --data DIR --abschnitt validierung --count count.json --training training.json --out validierung.json
```

- `count` importiert keine Simulation und gibt nur Zahlen aus: Setups je Abschnitt, Jahr, Richtung; je Arm; je Vorsprung 1, 2, 3; Ablehnungen je Grund (keine Balance, Zone, 2R, Doppelkerze, unvollständiger Tag, Lücke in den letzten 15 Kerzen, kein brauchbares Ziel); Stimmen je Wert
  (+1/0/−1/fehlt) und je Quelle; Datenhashes. **Keine** Kurse nach `t`, Renditen, Trefferquoten oder Ausstiege.
- `count.json` enthält die SHA-256 von `s63.py`, `s63_daten.py` und allen Datendateien. Vor der Rechnung legt `evaluate` im Datenordner `evaluate_<abschnitt>.lock` an (Commit, Zeit). Gibt es sie schon, wird der Lauf unabhängig von `--out` verweigert.
- `evaluate` bricht ab, wenn das Gate nicht bestanden ist, ein Hash von `count.json` abweicht, `s63.py` oder dieses Dokument nicht unverändert im aktuellen Commit liegen, dieses Dokument nicht Version 1.0 trägt oder die
  Ausgabedatei schon existiert. `validierung` verlangt zusätzlich H1 bestanden in `training.json` und dort dieselben Hashes und denselben Commit. Beim Training werden Kerzen ab 2024-01-01 vor der Rechnung abgeschnitten.
- Ausgabe je Arm (A, B, Rahmen ohne Urteil): Zahl, Mittel brutto und netto R, Stress, Trefferquote, Summe, Rückgang, Jahre, Long/Short, Ausstiegsgründe; dazu alle p-Werte, Holm, Intervall, Zahl offener Trades am
  Abschnittsende, Commit, Datenhash, `UNIVERSE_LIMITATION`. Brutto = dieselben Signale mit `CostModel(0, 0, 0)` und ohne Funding.
- Einzelne Trades und Rohdaten bleiben im Datenordner, nicht im Repo.

**Pflichttests (künstliche Daten, ohne Netz):**
1. **Kein Blick nach vorn:** Für 20 Setups sind Rahmen, alle 38 Stimmen und beide Urteile gleich, wenn alle Daten nach `t` gelöscht und wenn sie durch extreme Werte ersetzt werden. Das gilt auch für 15m-, 4h-, 1D-Kerzen, OI, Funding, GO und Tageswerte.
2. Bekanntheit: Tageswert von `d` stimmt um `d + 1` 00:00, nicht eine Sekunde davor, und nicht mehr um `d + 2` 00:00. OI-Schnappschuss jünger als 5 min zählt nicht. Große Order jünger als 2 s zählt nicht.
3. Holdout: Datei, Zeile und API-Antwort ab 2025-01-01 werden abgewiesen.
4. Auslöser: Rückkehr in Kerze 1, in Kerze 2, erst in Kerze 3 (kein Setup), Bruch über Mitternacht, zweites Setup am selben Rand und Tag, Doppelkerze.
5. Rechnung: Setup knapp über und knapp unter 2R netto; Handrechnung im Test.
6. Einheiten: an einem Beispiel mit bekannten Zahlen sind Kaufzonen, Open Interest und die Flow-Stimme von Arm B ungleich 0. Je Wert mindestens ein Fall +1, −1 und 0; Quelle bei Vorsprung 1 und 2; Urteil bei Vorsprung 2 und 3; fehlende Quelle bleibt 0 und senkt die Schwelle nicht.
7. Arm B ruft die echten Funktionen `build` und `verdict` auf (per Spion geprüft); neutrale Neigung handelt den näheren Rand. `val`, `vah` und Ziel des Rahmens sind die aus `desk`.
8. Alle Arme erhalten dieselbe Setup-Liste; Arm A ohne Urteil ergibt genau den Rahmen.
9. Zufall und Bootstrap: gleiche Startzahl, gleiches Ergebnis; auf reinem Rauschen (200 künstliche Reihen, Urteile in Serien, überlappende Trades) liegt p von H1 in höchstens 8 % der Fälle unter 0,05; ein eingebauter Vorteil von 0,5 R bei 200 Trades wird erkannt.
10. `count.json` enthält keinen Schlüssel für Rendite, R, Treffer oder Ausstieg; `evaluate` verweigert bei verfehltem Gate, falschem Hash und zweitem Lauf.

Abnahmebefehl: `python -m pytest tests/test_research_lab_s63.py tests/test_repo_quellen_namen.py -q`, danach die volle CI im Pull Request.

## 11. Ablauf

1. Codex baut Code und Tests nach Abschnitt 10 (Pull Request, keine Auswertung).
2. Unabhängige Prüfung des Codes auf Blick nach vorn, Kosten und Holdout; Funde beheben.
3. `laden` und `datenreife` auf dem Mac. GO braucht rund 30 GB Durchlauf, aber nur wenig Platz; nicht parallel zu den laufenden Aufnahmen mit hoher Last fahren (`nice -n 19`).
4. `count`. Verfehlt das Gate: KEIN URTEIL, Bericht, Ende.
5. Gate erreicht: Zähllauf hier eintragen, Version 1.0, Commit. Ab dann keine Änderung mehr.
6. `evaluate --abschnitt training`, einmal.
7. Nur bei bestandenem H1: `evaluate --abschnitt validierung`, einmal.
8. Bericht `docs/research_lab/berichte/S63_ACHT_QUELLEN.md`, Eintrag in `LOGBUCH.json`, Ergebnis an Uzi. Holdout bleibt zu.

Fehler im Code nach Schritt 6 werden offen berichtet. Ein zweiter Lauf ist nur bei einem belegten Rechenfehler erlaubt, mit beiden Ergebnissen im Bericht.
Findet Codex beim Bauen einen Widerspruch zwischen diesem Dokument und dem Code, gilt: vor Schritt 4 Dokument als neue 0.x-Version korrigieren und die Stelle im Pull Request nennen; nie still abweichen.

## 12. Bekannte Schwächen

- Zwölf Werte und damit drei Quellen fehlen; die Schwelle 3 von praktisch fünf Quellen ist strenger als live.
- Viele Werte messen dasselbe (Kurs über oder unter einem Mittel). „Mehrere Quellen einig“ ist deshalb weniger Bestätigung, als es klingt.
- Die Lesart von Open Interest und Funding ist gesetzt, nicht belegt.
- Der Coin-Korb für die USDT-Dominanz stammt aus dem heutigen Katalog; untergegangene Coins können fehlen.
- Mengen in BTC (Schwelle 400 BTC für Kaufzonen) bedeuteten 2020 etwas anderes als 2024.
- Ähnliche Regeln aus Indikatoren, Orderflow und Range-Rändern hatten in S24, S26, S28, S40 und S55 keinen Vorteil. Ein Durchfallen wäre keine Überraschung.

## 13. Klarstellungen 0.3 → 0.4 (27.12.2026, vor dem Zähllauf, ohne Blick auf echte Fälle)

- **Offener POC:** Band ab der Unterkante der Zeile, siehe Abschnitt 6. Der erste Code prüfte ab der Mitte und verwarf einen POC schon bei einer fehlenden Minute; beides ist behoben.
- **Ablehnungen:** „keine Balance“ und „unvollständiger Tag“ zählen Tage, „Lücke in den letzten 15 Kerzen“ zählt Stunden, die übrigen Gründe zählen Auslöser. Ein erneuter Bruch nach einem Setup am selben Rand wird nicht gezählt, weil das den Verlauf nach `t` verriete.
- **Gleiche Sicht:** `count` lädt je Abschnitt nur Daten bis zum Abschnittsende, genau wie `evaluate`. `evaluate` vergleicht die Fallzahlen vor der Sperre; erst die Rechnung selbst verbraucht den Lauf.
- **Saubere Arbeitskopie:** `evaluate` verlangt, dass keine versionierte Datei ohne Commit geändert ist. Einzelne Trades liegen danach als `trades_<abschnitt>.json` im Datenordner.
- **Datenreife:** Ein OI-Tag zählt ab 260 von 288 Schnappschüssen. Ein Ausfall von MA, UD oder GO zeigt sich als nicht geladene Datei oder verfehlte Datenreife; beides stoppt die Studie vor dem Zähllauf.
- **Auslegungen beim Bau:** Die Range eines Tages wird beim ersten auswertbaren Stundenschluss bestimmt und gilt bis Tagesende. Schließt die Bruchkerze genau am Rand, zählt sie als Bruchkerze. Doppelkerzen werden vor Zone und 2R verworfen. Gleich weit entfernte offene POCs auf beiden Seiten stimmen 0. Ist Arm A in Z2 leer, gilt p = 1.
