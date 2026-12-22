# Rust-Engine (Mission B): Prototyp des Rechenkerns

Stand 23.12.2026. **Isolierter Prototyp:** kein Netz, keine Datenbank, kein Dienst, von keinem TIM-Programm aufgerufen.
Er ersetzt nichts. Python bleibt die Referenz (`src/data_ingestion/aggregator.py`, `src/orderflow/live_state.py`).

## Was er tut

`tools/rust/engine` liest einen aufgezeichneten Trade-Strom von stdin und gibt JSON-Zeilen aus:

- geschlossene Kerzen 1m, 5m, 15m, 1h, bei 1m mit Footprint je Preisstufe,
- eine Zeile je Lücke: Nummern, Zeitspanne und ab wann sie bekannt war (`missing` = nie geliefert, `late` = zu spät geliefert),
- auf Anfrage die Lage zu einem Zeitpunkt: Fenster 1m/5m/15m, die letzten 23 Minuten, Tages-CVD, Tages-Hoch/-Tief.

Eingabe: `T <verfügbar_ms> <aggTrade-JSON>` für einen Trade, `S <jetzt_ms>` für eine Lage. Aufruf: `tim-engine 5 < strom`
(5 = Höhe einer Preisstufe). Bauen: `cargo build --release --locked` in `tools/rust/engine`.

## Regeln

- **Laufende Summen statt Neuberechnung:** Jeder Trade trägt die Summen bis zu ihm. Ein Fenster ist die Differenz zweier
  Einträge, der Aufwand je Lage hängt nicht mehr von der Fensterlänge ab.
- **Exakt:** Preise und Mengen sind ganze Zahlen in 1e-8. Kerzen führen zusätzlich die Kommazahl-Summe in
  Trade-Reihenfolge, weil TIM heute diesen Wert speichert.
- **Was nicht exakt geht, endet mit Exit 2** (Exponenten, mehr als 8 Nachkommastellen, Überlauf, Zeiten außerhalb von Python,
  kaputte Zeile, Lage rückwärts, dieselbe Nummer mit anderem Inhalt, Zahlen, deren Kommawert als andere Dezimalzahl zurückkommt).
  Dann entscheidet Python, wie bei `tools/rust/aggreduce`. Grenze heute: 90 Mio. Stück je Fenster, für BTC weit weg, für sehr
  billige Coins zu wenig.
- **Sichtbarkeit wie im Python-Tracker:** Eine Lage sieht nur Trades, die bis dahin geschehen und verfügbar waren, immer als
  lückenlosen Anfang des Stroms. Das gilt auch für Lücken und Zähler: Was später bekannt wird, ändert keine frühere Lage.
  Ausnahme ist `not_yet_visible`, eine reine Buchführung des Lesers.
- **Späte Trades** werden gezählt, nie rückwirkend eingefügt, und verschieben die Nummerngrenze nicht.
- **Lücken sind nie still:** `status` ist `OK` (alle 23 Minuten belegt), `LÜCKE`, `VERZUG` (letzter Trade älter als 120 s) oder
  `UNBEKANNT`. Kerzen, Fenster, einzelne Minuten und der Tag tragen `complete`. Eine Lücken-Zeile kann eine schon ausgegebene Kerze
  zurücknehmen: Wer Kerzen liest, muss sie anwenden. Annahme: Ein nie gelieferter Trade geschah zwischen seinen Nachbarn.
  Erkannt wird das an fortlaufenden Nummern, also bei Binance. Hyperliquid braucht eine eigene Regel.
- **Wiederholung, Nachlieferung, Widerspruch** werden unterschieden, solange die Nummern noch im Speicher sind (30 Minuten). Danach
  zählt die Lieferung als `unchecked`.

## Bewusst anders als Python

Nach mehr als 30 stillen Minuten nimmt der Python-Tracker auch einen Trade an, der älter ist als der letzte. Der Rechenkern verwirft
ihn wie sonst als verspätet, so wie es der Kerzen-Teil von TIM verlangt.

## Nachweis

`tests/test_engine_rust.py` vergleicht ohne Toleranz mit Python: 100 Zufallsmärkte über gut zwei Stunden mit Lücken, Wiederholungen,
Nachlieferungen, späten Trades, Trades ohne Seite, langen Pausen und Tageswechsel, mit Lagen genau vor, auf und nach den Fenstergrenzen.
Welche Trades zählen, entscheidet der Python-Tracker selbst. `complete` wird gegen den vollen Zufallsmarkt geprüft. 20 weitere Märkte
zeigen, dass spätere Lieferungen keine frühere Lage ändern. Jeder Fund der ersten Prüfrunde hat einen eigenen Test.

**Ohne gebautes Programm werden die Tests übersprungen, auch in der CI.** Mit `TIM_ENGINE_REQUIRED=1` schlagen sie dann fehl.

## Noch nicht enthalten

Orderbuch, Absorption an Leveln, Welle und Text, Perp-Delta, Börsenempfang, Datenbank-Schreiber, laufender Austausch mit Python, Neustart
aus gespeicherten Trades. Nicht mit echten Börsentagen geprüft.
