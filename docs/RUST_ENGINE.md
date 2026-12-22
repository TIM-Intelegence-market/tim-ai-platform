# Rust-Engine (Mission B): Prototyp des Rechenkerns

Stand 23.12.2026. **Isolierter Prototyp:** kein Netz, keine Datenbank, kein Dienst, von keinem TIM-Programm aufgerufen.
Er ersetzt nichts. Python bleibt die Referenz (`src/data_ingestion/aggregator.py`, `src/orderflow/live_state.py`).

## Was er tut

`tools/rust/engine` liest einen aufgezeichneten Trade-Strom von stdin und gibt JSON-Zeilen aus:

- geschlossene Kerzen 1m, 5m, 15m, 1h, bei 1m mit Footprint je Preisstufe,
- auf Anfrage die Lage zu einem Zeitpunkt: Fenster 1m/5m/15m, die letzten 23 Minuten, Tages-CVD, Tages-Hoch/-Tief.

Eingabe: `T <verfügbar_ms> <aggTrade-JSON>` für einen Trade, `S <jetzt_ms>` für eine Lage. Aufruf: `tim-engine 5 < strom`
(5 = Höhe einer Preisstufe). Bauen: `cargo build --release --locked` in `tools/rust/engine`.

## Regeln

- **Laufende Summen statt Neuberechnung:** Jeder Trade trägt die Summen bis zu ihm. Ein Fenster ist die Differenz zweier
  Einträge, der Aufwand je Lage hängt nicht mehr von der Fensterlänge ab.
- **Exakt:** Preise und Mengen sind ganze Zahlen in 1e-8. Kerzen führen zusätzlich die Kommazahl-Summe in
  Trade-Reihenfolge, weil TIM heute diesen Wert speichert.
- **Was nicht exakt geht, endet mit Exit 2** (Exponenten, mehr als 8 Nachkommastellen, Überlauf, kaputte Zeile, Zeit rückwärts).
  Dann entscheidet Python, wie bei `tools/rust/aggreduce`.
- **Sichtbarkeit wie im Python-Tracker:** Eine Lage sieht nur Trades, die bis dahin geschehen und verfügbar waren, immer als
  lückenlosen Anfang des Stroms. Zu späte Trades werden gezählt, nie rückwirkend eingefügt.
- **Lücken sind nie still:** `status` ist `OK`, `LÜCKE`, `VERZUG` (letzter Trade älter als 120 s) oder `UNBEKANNT`. Kerzen und
  Tageswerte tragen `complete`. Eine Lücke wird an fortlaufenden Trade-Nummern erkannt, das gilt für Binance. Hyperliquid-Nummern
  sind nicht fortlaufend, diese Quelle braucht später eine eigene Regel.

## Nachweis

`tests/test_engine_rust.py` vergleicht Kerzen und Fenster ohne Toleranz mit der Python-Referenz, dazu Footprint und CVD mit
exakten Summen. Die Ströme enthalten Lücken, Wiederholungen, späte Trades, Trades ohne Seite, Tageswechsel und Verzug. Der Tageswert
des Python-Trackers ist auf 4 Stellen gerundet, dort gilt nur diese Rundung als Abweichung. **Ohne gebautes Programm werden die Tests
übersprungen, auch in der CI.**

## Noch nicht enthalten

Orderbuch, Absorption an Leveln, Welle und Text, Perp-Delta, Börsenempfang, Datenbank-Schreiber, laufender Austausch mit Python, Neustart
aus gespeicherten Trades. Nicht mit echten Börsentagen geprüft.
