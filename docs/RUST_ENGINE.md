# Rust-Engine (Mission B): Prototyp des Rechenkerns

Stand 25.12.2026. Der Rechenkern hat kein Netz und keine Datenbank und ersetzt nichts: Python bleibt die Referenz
(`src/data_ingestion/aggregator.py`, `src/orderflow/live_state.py`). Der Empfänger mit Speicher (weiter unten) kann seit dem
25.12.2026 die Live-Trades für TIM speichern, aber nur mit dem Schalter `TIM_TRADE_RECEIVER` (letzter Abschnitt). Ohne ihn ruft
kein TIM-Programm den Rust-Code auf.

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
  Ausnahme ist `reader`, die Buchführung des Lesers. `held_back` daraus steht wie in Python im `snapshot_hash`.
- **Späte Trades** werden gezählt, nie rückwirkend eingefügt, und verschieben die Nummerngrenze nicht.
- **Lücken sind nie still:** `status` ist `OK` (alle 23 Minuten belegt), `LÜCKE`, `VERZUG` (neuester Trade älter als 15 s) oder
  `UNBEKANNT`. Kerzen, Fenster, einzelne Minuten und der Tag tragen `complete`. Eine Lücken-Zeile kann eine schon ausgegebene Kerze
  zurücknehmen, denn eine Kerze sagt nur, was bei ihrem Schluss bekannt war: Wer Kerzen liest, muss sie anwenden. Annahme: Ein nie gelieferter Trade geschah zwischen seinen Nachbarn.
  Erkannt wird das an fortlaufenden Nummern, also bei Binance. Hyperliquid braucht eine eigene Regel.
- **Wiederholung, Nachlieferung, Widerspruch** werden unterschieden, solange die Nummern noch im Speicher sind (30 Minuten). Danach
  zählt die Lieferung als `unchecked`.

## Die ganze Orderflow-Lage (`tools/rust/engine/lage.py`)

Rust liefert die Summen, auch je Preisstufe der letzten 15 Minuten. Tempo, Welle, Urteil an den Leveln, Perp-Delta und Text rechnen die
unveränderten Funktionen aus `src/orderflow/live_state.py`. Das Ergebnis ist dieselbe Lage mit demselben `snapshot_hash`. Einziger Unterschied
außerhalb des Hashs ist `late_dropped`: Python zählt eine Nachlieferung mit kleinerer Nummer gar nicht und einen zweimal gelieferten späten
Trade doppelt.
Zusätzlich steht in `quality`, ob die Werte auf lückenlosen Daten beruhen. Der Hash deckt das nicht ab. Pythons `quality`
(seit 26.12.2026) sagt dasselbe gröber: fehlende Trade-Nummern, betroffene Fenster und das Alter des letzten Trades.

Die Preisstufen addiert Python als Kommazahlen ab Fensterbeginn. Damit das bitgleich bleibt, summiert Rust sie als Einziges bei jeder Lage neu.

Gemessen in der Cloud mit 95.600 künstlichen Trades in 30 Minuten (53 je Sekunde): 0,7 ms in Rust plus 0,2 ms in Python, gegen 378 ms für die
heutige volle Rechnung. Ohne Übertragung zwischen den Prozessen. Im ungünstigsten Fall, Preise zufällig über 60 USD verteilt, 4,3 ms bei
189 und 54 ms bei 1.393 Trades je Sekunde über 30 Minuten.

## Bewusst anders als Python

Nach mehr als 30 stillen Minuten nimmt der Python-Tracker auch einen Trade an, der älter ist als der letzte. Der Rechenkern verwirft
ihn wie sonst als verspätet, so wie es der Kerzen-Teil von TIM verlangt.

## Nachweis

`tests/test_engine_rust.py` vergleicht ohne Toleranz mit Python: 100 Zufallsmärkte über gut zwei Stunden mit Lücken, Wiederholungen,
Nachlieferungen, späten Trades, Trades ohne Seite, langen Pausen und Tageswechsel, mit Lagen genau vor, auf und nach den Fenstergrenzen.
Verglichen wird die ganze Lage samt `snapshot_hash`. Welche Trades zählen, entscheidet der Python-Tracker selbst. `complete` wird gegen den vollen Zufallsmarkt geprüft. 20 weitere Märkte
zeigen, dass spätere Lieferungen keine frühere Lage ändern. Jeder Codefund der vier Prüfrunden hat einen eigenen Test.

**Ohne gebautes Programm werden die Tests übersprungen, auch in der CI.** Mit `TIM_ENGINE_REQUIRED=1` schlagen sie dann fehl.

### Echte Börsentage (23.12.2026)

Sechs Tage Binance USD-M BTCUSDT (10.09.2023, 05.03., 04.08., 05.08., 06.08. und 05.12.2024), 19,8 Mio. Trades, Prüfsummen von Binance bestätigt,
darunter der Absturztag 05.08.2024 mit bis zu 434.960 Trades in 30 Minuten:

- alle 11.064 Kerzen mit Footprint gleich, kein Trade ging an Python zurück,
- 936 ganze Lagen gleich mit der heutigen und mit der schnelleren Python-Fassung aus Mission A, einschließlich `snapshot_hash`,
- 312 weitere Lagen mit absichtlich verlorenen, doppelten und verspäteten Trades: `snapshot_hash` gleich, Status immer `LÜCKE`.

Rechenzeit je Lage auf demselben Cloud-Rechner, Mitte aus 40 Lagen im Sekundentakt. Rust mit Übergabe als JSON und Python-Zusammenbau:

| Trades in 30 Minuten | Python heute | Python Mission A | Rust |
|---:|---:|---:|---:|
| 30.076 | 110 ms | 17 ms | 0,5 ms |
| 123.421 | 494 ms | 74 ms | 1,8 ms |
| 434.468 | 1.963 ms | 318 ms | 3,9 ms |

Die Archivdateien enthalten keine Ankunftszeit, sie war künstlich (20 bis 900 ms). Kurse, Mengen, Seiten und Handelszeiten sind echt. Nicht
gemessen: Mac, laufender Börsenempfang, Datenbank.

## Gesichert, Absturz und Wiederanlauf (`src/pipeline.rs`)

Vertrag für einen späteren Dienst. Speicher und Börse sind Schnittstellen, simuliert im Kern, echt in den beiden letzten Abschnitten.

- **Zwei Zustände statt zweier Marken.** `live` enthält jeden angenommenen Trade. `durable` ist ein zweiter Rechenkern, der einen
  Trade erst bekommt, wenn dessen Speichern bestätigt ist. Eine Auswertung, die nur Gesichertes nutzen darf, liest nur `durable`.
- **`durable_through`** ist die letzte Nummer, vor der seit dem ersten gespeicherten Trade nichts fehlt. Offene Lücken stehen einzeln in
  `open_gaps`. Eine Lücke, die die Börse nie nachliefert, bleibt offen, bis ein Mensch sie abschließt. Über Trades vor seinem
  Anfang sagt der Fortschritt des Speichers nichts. Beginnt er später als zuvor, schließt das deshalb keine Lücke, die er
  einmal genannt hat: Sie bleibt in `open_gaps` und wird weiter nachgefragt, bis der Speicher ihre Trades bestätigt hat, und
  `durable_through` bleibt so lange vor ihr stehen. Was der Speicher von einer Lücke bestätigt hat, speichert die Reparatur
  nicht noch einmal, und ihre Frage an die Börse beginnt beim ersten Trade der Lücke, der nicht bestätigt ist (ist alles
  bestätigt, fragt sie nicht). Das gilt auch, wenn der Neuaufbau der Zustände danach scheitert; bis er gelingt, bleibt die
  Lücke eine der Zustände.
- **Speichern:** höchstens 200 Trades, Fortschritt und Lücken in einer Transaktion. Bleibt die Antwort aus, gehen dieselben Trades noch
  einmal hin. Gleicher Inhalt ändert nichts, anderer Inhalt unter derselben Nummer hält den Dienst an.
- **Lücke im Strom:** erst nachfragen, dann weiterrechnen. Gelingt das nicht, zeigen beide Zustände die Lücke. Wird sie später
  gefüllt, werden beide Zustände aus dem Speicher neu aufgebaut, nichts wird in einen laufenden Zustand eingefügt.
- **Verspätet aus dem Strom:** Kommt ein Trade nach neueren an, gilt dasselbe. `repair_pending` ist wahr, bis `heal` beide Zustände neu aufgebaut
  hat. Fehlt der Trade in `durable`, bleibt seine Nummer so lange auch in `open_gaps`, selbst wenn der Speicher ihn schon hat. Fehlt er nur in
  `live`, meldet das allein `repair_pending`. `durable_through` verspricht nie mehr, als `durable` enthält, und geht nie über den
  letzten Trade hinaus, den `durable` zum Zeitpunkt der Lage schon zeigt.
- **Volle Warteschlange:** Neue Trades werden nicht mehr angenommen, `overloaded` steht auf wahr, der Speicherbedarf bleibt begrenzt.
  Sobald Platz ist, holt der Dienst sie lückenlos von der Börse nach. Die neuesten lückenlosen Trades des Stroms (höchstens 1.000)
  bleiben so lange liegen und schließen an, sobald das Nachgeholte bis zu ihnen reicht. Folgen sie direkt auf den letzten bekannten
  Trade, braucht es die Börse dafür nicht: Sie gehen mit dem nächsten Trade des Stroms oder nach der nächsten Reparatur (`heal`,
  danach `join`) hinein, und zwar bevor ein neuer Trade den vordersten von ihnen verdrängen kann. Dasselbe gilt für einen Trade,
  den der Strom verspätet bringt: Folgt er direkt auf den letzten bekannten, geht er hinein und die liegengebliebenen hinter ihm;
  fehlte er direkt vor ihnen und ist noch kein Platz, wartet er vor ihnen. So endet
  die Überlastung auch, wenn die Abfrage der Börse dem Strom dauernd etwas hinterherläuft oder gerade nichts zeigt. Ein Trade, der
  nicht neuer ist als der letzte bekannte (verspätet oder wiederholt), wird nie nachgeholt, denn das Nachholen beginnt hinter dem
  letzten bekannten. Er geht deshalb auch während einer Überlastung und während des Aufholens nach einem Neustart hinein, sobald
  Platz ist, wie zu jeder anderen Zeit, und die liegengebliebenen Trades, die an den letzten bekannten anschließen, gehen
  hinter ihm hinein wie hinter jedem anderen. Ohne Platz bleibt er draußen, und das wird gemeldet (`left_out`, siehe „Live-Empfang"):
  Liegt er in einer Lücke, kommt er mit ihr; vor dem ersten gespeicherten Trade holt ihn niemand. Angekommen sind
  sie in dem Moment, in dem sie hineingehen: mit der Seite, an die sie anschließen, mit dem Trade, der sie mitnimmt, oder am Ende
  der Reparatur. Deren Anfang wäre zu früh: Sie fragt die Börse und kann Sekunden dauern.
- **Absturz:** Was nur im Arbeitsspeicher lag, ist weg und wird von der Börse nachgeholt, beginnend hinter dem letzten gespeicherten
  Trade. Dazu lädt der Dienst alle Trades seit Tagesbeginn, mindestens 30 Minuten, und den letzten davor. Ist noch nichts gespeichert,
  beginnt der Dienst neu: Trades vor dem ersten gespeicherten holt niemand nach.
- **Ursprüngliche Verfügbarkeit** muss je Trade mitgespeichert werden, sonst lässt sich eine frühere Lage nicht nachrechnen. Die heutigen
  Tabellen speichern nur die Ankunft in der Datenbank. Nachgeholte Trades tragen den Zeitpunkt des Nachholens.
  Kommt derselbe Trade auf zwei Wegen, zählt die erste Ankunft. **Angekommen** ist ein Trade, sobald er in der Warteschlange oder im Speicher
  steht. Ein Abruf, den der Speicher abgelehnt hat, oder ein Trade, der mit einem Absturz verloren ging, zählt erst beim nächsten Mal: Vorher
  hat ihn kein gültiger Zustand mehr, und eine Rückdatierung ließe die Vergangenheit etwas wissen, das sie nicht wusste. Eine `live`-Lage von
  kurz vor einem Absturz lässt sich deshalb nicht immer nachrechnen, eine `durable`-Lage enthält nur Gespeichertes.
- **Voraussetzungen:** fortlaufende Nummern und eine Börse, die alte Trades nach Nummer liefert. Für Hyperliquid gilt dieser Teil nicht.
- **Rückweg:** Der Dienst schreibt nur in seine eigene Datenbank. Abschalten genügt, Python läuft unverändert weiter.

`tests/recovery.rs` (`cargo test --release --locked`) spielt 200 Zufallsmärkte mit zusammen über 1.000 Abstürzen durch: vor und nach dem
Speichern, bei verlorener Bestätigung, bei verspäteten Trades, bei nicht erreichbarem Speicher oder nicht erreichbarer Börse und bei voller Warteschlange. Die Hälfte beginnt mit leerem Speicher.
Unterwegs und am Ende werden Fenster, Minuten und Tag gegen eine Nachzählung ohne Rechenkern geprüft, am Ende zusätzlich gegen den
ungestörten Lauf. Echte Transaktionen und Prozessabbrüche prüft der Abschnitt „Speicher“.

## Orderbuch (`src/book.rs`)

Gleiche Regeln wie `src/research_lab/depth/sync.py` (Binance USD-M). Nach Lücke, Abbruch oder überkreuztem Buch gibt es keine Preise, bis
ein neues Startbild nachweislich an den Strom anschließt. 40 Zufallsläufe stimmen Schritt für Schritt mit Python und mit dem
simulierten echten Buch überein. Der Spot-Strom hat andere Anschlussregeln und fehlt noch.

## Noch nicht enthalten

Arbeiter nach dem Speichern (Kerzen in der Datenbank): Der bleibt auch im Einsatz Python, und die Lagen des Rust-Kerns
gehen dort an niemanden. Der Ablauf mit Wiederanlauf gibt bisher nur Lagen aus, keine Kerzen. Der Rechenkern ist mit echten Börsentagen geprüft, der Wiederanlauf und das Orderbuch nicht.

## Live-Empfang (getrennter Test)

`tools/rust/receiver` ist ein eigenes Programm, damit der Rechenkern ohne Netz bleibt. Es liest nur öffentliche
Binance-Spot-Trades (feste Adressen, kein Schlüssel, kein Konto), hält sie im Arbeitsspeicher oder in einer Testdatenbank
(nächster Abschnitt) und schreibt einen Mitschnitt in einen neuen Ordner. TIM ruft es nur mit dem Schalter auf (letzter Abschnitt).

- Aufruf: `tim-receiver symbol=BTCUSDT seconds=600 out=<neuer Ordner>`. Für lange Läufe `keep=10`: gerechnet wird jede Sekunde,
  aufgeschrieben jede zehnte Lage. Prüfen: `python tools/rust/receiver/pruefen.py <Ordner> every=60` (Börse und Python).
- Der Leser stempelt nur die Ankunft; gerechnet wird in einem zweiten Thread. Mehr als 100.000 unverarbeitete Nachrichten,
  60 s Stille oder ein Fehler beenden die Verbindung; neu verbunden wird nach 2 bis 32 s. Die Nachricht, die keinen Platz mehr
  fand, gibt der Leser nicht weiter. Er merkt sich aber die kleinste und die größte Trade-Nummer, die er so auslassen musste
  (`left_out` im Bericht). Dort stehen auch die Trades, die der Rechenkern nicht nehmen konnte, weil sie verspätet kamen und
  seine Warteschlange voll war. Solange die kleinste und die größte dieser Nummern nicht gespeichert sind, heißt kein Lauf
  vollständig.
- Der Lauf endet zu einem festen Zeitpunkt. Ab dann beginnt der Leser kein Lesen mehr und gibt nichts mehr weiter, auch nicht,
  was ein vorher begonnenes Lesen erst danach bringt; er beendet sich selbst. Gelesen ist eine Nachricht in dem Moment, den der
  Leser direkt nach dem Lesen festhält, und nur dieser Moment entscheidet: Einen früheren kennt das Programm nicht. Liegt er am
  Ende des Laufs oder danach, gehört die Nachricht nicht zum Lauf, wie eine, die einen Augenblick später käme. Das gilt auch,
  wenn die Börse sie vorher gesendet hat oder der Leser nur zwischen dem Lesen und dem Festhalten aufgehalten wurde. Sie wird
  nirgends vermerkt; die Frage am Ende kann sie bringen, der nächste Start holt sie. Beim Aufbau einer neuen Verbindung wartet kein
  einzelner Schritt länger als bis dahin. Das ist keine Grenze für den ganzen Aufbau: Die Namensauflösung hat keine eigene, und
  mehrere Antworten nacheinander können zusammen länger dauern. Der Lauf wartet mindestens 30 s auf den Leser und nimmt alles,
  was er bis dahin übergibt. Hat der Leser aufgehört, wenn der Lauf zuletzt nachsieht, kennt der Lauf alles, was zu ihm gehört:
  Es kam über die Warteschlange, oder es steht in `left_out`. Sonst heißt er nicht vollständig (`reader_stopped`).
- Fehlende Trades werden alle 5 s über REST nachgeholt (`429`/`418` mit `Retry-After`). Eine unlesbare Nachricht wird nur gezählt
  (`unreadable`), auch wenn ihre Trade-Nummer lesbar wäre und nur ein anderes Feld fehlt, etwa die Sendezeit. War sie ein
  Trade und ist schon ein Trade mit kleinerer Nummer bekannt, zeigt der nächste Trade die Lücke in der Nummernfolge, und sie
  wird nachgeholt. Nach der letzten Nachricht eines Laufs bringt sie nur die Frage am Ende, soweit die Börse sie dann schon zeigt.
  Ist noch kein Trade bekannt (leerer Speicher, erste Nachrichten des Laufs), fragt niemand nach ihr: Der Lauf beginnt mit dem
  ersten lesbaren Trade und kann vollständig heißen, obwohl davor ein unlesbarer kam; davon zeugt nur die Zahl bei
  `unreadable`. Gezählt wird, was der Leser weitergeben konnte: Eine unlesbare Nachricht, die keinen Platz mehr fand, steht
  nicht dort; die Verbindung gilt dann als verloren (`lost`).
- `serverShutdown` wird nur gezählt: die Verbindung wird erst neu aufgebaut, wenn der Server sie wirklich trennt.
- Prüfung: `tests/test_receiver_rust.py` stellt eine Börse nach (verlorene, doppelte, kaputte und fremde Nachrichten, Stille,
  Abbrüche, abgelehnte Abrufe). Jeder Trade zwischen dem ersten und dem letzten muss genau einmal und unverändert gespeichert sein.
  In der CI wird kein Rust gebaut, dort wird der Test übersprungen.

Lauf mit der echten Börse (Mac, 23.12.2026, 10 Minuten, BTCUSDT Spot, ruhiger Markt mit 9,5 Trades/s, Commit 6bffe4e):

- 5.729 Trades empfangen, Verbindung nie getrennt, nichts nachgeholt. Danach dieselben Nummern über REST abgefragt: 0 Abweichungen.
- 601 gezeigte Lagen, eine je Sekunde: `snapshot_hash` gleich wie im Python-Tracker auf demselben Mitschnitt.
- Vom Handel bis zur Ankunft p50 116 ms, p95 124 ms (Uhren nur auf ±150 ms verglichen). Ankunft bis gerechnet p50 0,06 ms,
  p95 0,31 ms. Lage p50 0,43 ms, p95 0,87 ms. 0,6 s Rechenzeit in 10 Minuten, 19 MB Arbeitsspeicher.
- Status immer `LÜCKE`, weil 10 Minuten die 23 für `OK` nötigen Minuten nicht belegen.

Lauf über 24 Stunden (Mac, 23.12.2026 13:05 bis 24.12. 13:05, BTCUSDT Spot, Commit 3b71a15, ohne Speicher):

- 1.126.470 Trades, eine Verbindung, nichts nachgeholt, keine Nummer fehlt. Alle danach über REST abgefragt: 0 Abweichungen.
- Jede 60. aufgeschriebene Lage geprüft: 145 gleich wie der Python-Tracker auf demselben Strom, 145 gleich wie aus den gespeicherten
  Trades. Die zweite Prüfung meldete zuerst eine Abweichung. Ursache war `pruefen.py`: Python bekam nur 31 Minuten Verlauf und kannte
  ein älteres Tageshoch oder Tagestief nicht. Behoben, mit eigenem Test.
- Handel bis Ankunft p50 134 ms, p95 183 ms, p99 379 ms (Uhren ±149 ms). Ankunft bis gerechnet p50 0,07 ms, p95 0,33 ms. Lage p50
  0,97 ms, p95 2,2 ms, höchstens 91 ms. Spitze 1.177 Trades in einer Sekunde.
- 847 Trades (0,08 %) kamen später als 2 s an, höchstens 44 s, in zwei Ereignissen: 23.12. 23:28 und 24.12. 04:19 bis 04:20. Es war
  jeweils ein Stau mit anschließender Nachlieferung. TIM sah das erste genauso (146 Trades über 2 s) und verlor beim zweiten die
  Verbindung. Der Verzug lag also auf dem Weg von der Börse, nicht im Programm. **Der Status blieb dabei `OK`,** weil
  `VERZUG` erst ab 120 s galt. Seither gilt 15 s: außerhalb der zwei Ereignisse war der neueste Trade nie so alt (höchstens
  10,5 s, echte Marktruhe), in beiden Ereignissen schon. Der Wert passt für BTCUSDT; selten gehandelte Coins brauchen einen eigenen.
  Pythons `stale` bleibt bei 120 s. Derselbe Mitschnitt neu gerechnet: 5 von 8.641 Lagen wechseln auf `VERZUG`, alle in den zwei Ereignissen, sonst
  ist jedes Feld gleich.
- Nicht belegt: ein echter Abbruch der eigenen Verbindung, mehr als 24 Stunden, ein Sturmtag.

## Speicher (getrennter Test)

`tools/rust/receiver/src/db.rs` speichert in PostgreSQL, in TIMs unveränderten Tabellen und nach den Regeln von
`DurableIngestionStore`. Einschalten: `store=postgres` und `TIM_ENGINE_TEST_DATABASE_URL`. Ein Bündel (höchstens 200 Trades) ist
eine Transaktion und hinterlässt, was `ingest_trade` für dieselben Trades nacheinander hinterlässt: Rohdaten, Arbeitszeilen mit
Prüfsummen, Cursor, Lücken, Zähler.

- **Schutz:** nur eine Datenbank auf demselben Rechner, deren Name mit `tim_engine_test` beginnt. Alles andere wird abgelehnt.
  Die eine Ausnahme ist der Einsatz (letzter Abschnitt): mit `database=<Name>` genau die so benannte Datenbank auf demselben Rechner.
- **Zusätzlich zu Python:** gefüllte Lücken werden in derselben Transaktion geschlossen. Die erste Ankunft jedes Trades steht in
  einer eigenen Tabelle `engine_trade_availability`, weil TIMs Tabellen dafür keinen Platz haben und ein Neustart sie braucht.
  Im Einsatz entfällt beides.
- **Ausfall:** ohne Antwort der Datenbank wird weiter gerechnet, die Trades warten, jede Sekunde ein neuer Versuch. Ist offen, ob
  ein Bündel noch gespeichert wurde, wird es wiederholt und als doppelt erkannt. Anderer Inhalt unter bekannter Nummer beendet das Programm.
- Prüfung: `tests/test_store_rust.py` (`TIM_DURABLE_TEST_DATABASE_URL` auf eine leere Datenbank `tim_engine_test…`; die Tests leeren
  deren Tabellen). 24 zufällige Folgen mit Lücken, Doppelten, Verspäteten und vollen Warteschlangen ergeben dieselben Zeilen wie
  Python. Dazu 6 Läufe mit je bis zu drei `SIGKILL` und getrennten Verbindungen, drei Ausfälle mit verschluckten Antworten und
  ein Neustart, bei dem die Börse zuerst ablehnt. In der CI wird auch dieser Test übersprungen.
- Tempo (Cloud, leere Testdatenbank, je zwei Läufe mit 20.000 Trades, Bündel 200): Rust 12.200 bis 13.100 Trades/s, Python
  `ingest_live_bundle` 11.100 bis 11.500. Einzeln gespeichert ist Rust langsamer (rund 400 gegen 490 Trades/s), auch wegen der
  zusätzlichen Tabelle. Das Speichern ist also kein Grund für Rust.
- Ankunft bis bestätigt gespeichert mit nachgestellter Börse (Cloud, 5.897 Trades in 20 s): p50 4,6 ms, p95 8,2 ms, höchstens 30 ms.
- Am Mac (24.12.2026, 13:43 bis 14:23, echte BTCUSDT-Trades, eigener Testserver mit PostgreSQL 16, Commit df6963d): 9 Minuten Lauf,
  `SIGKILL`, 1 Minute Pause, 30 Minuten Lauf mit einem harten Datenbank-Ausfall von 1 Minute. Danach 34.169 Trades, alle wie bei der
  Börse, keine Nummer fehlt oder ist doppelt, alle Prüfsummen wie Python, 181 von 181 Lagen stimmen mit den gespeicherten Trades überein.
- Ankunft bis Schreiben der Arbeitszeile, kurz vor dem Bestätigen (Mac, 14.830 Trades nach dem Ausfall): p50 12,5 ms, p95 26 ms,
  höchstens 512 ms. Trades aus dem Ausfall warteten bis zu 60 s.
- Der Median je Minute stieg im Lauf von 4 auf 13 bis 19 ms, während die unbearbeiteten Arbeitszeilen auf 34.169 wuchsen (im Test
  bearbeitet sie niemand). Nachgemessen in der Cloud (Bündel von 5, bis 36.801 offene Zeilen): von 3,5 auf 7,8 ms, und das Zählen
  der offenen Zeilen bei jedem Bündel wuchs dabei von unter 0,2 auf 4,7 ms, erklärt den Anstieg also ganz. Das bleibt so: Eine
  Fassung, die nur einmal je Sekunde zählte (#590), übersah andere Schreiber und Arbeiter, meldete einen falschen Höchststand und
  konnte die Kapazität überschreiten. Python zählt genauso, und die Warteschlange ist auf 50.000 Zeilen begrenzt.
- **Volle Tabelle:** Beim Verbinden werden nur die Nummern der letzten zwei Tage vor dem neuesten Trade gelesen, mehr braucht keine
  Lage. Der Anker (`first_id`) liegt dann dort; über ältere Trades sagt der Fortschritt nichts, und ältere Lücken bleiben TIMs
  Nachlieferung überlassen, außer der Lücke direkt vor dem Anker. Der Anker wird bei jedem Verbindungsaufbau neu bestimmt und
  rückt in einer bestehenden Verbindung nicht nach. Zurück geht er nur, wenn die Tabelle vor ihm nichts hat und ein älterer
  Trade gespeichert wird: Dann ist dieser der erste. Eine Lücke, die das laufende Programm schon kannte, behält es, auch wenn
  der Anker nach einem neuen Aufbau hinter ihr liegt (siehe `open_gaps`). Der erste Trade eines Zeitpunkts wird über den Zeitindex gesucht, denn die einfache Abfrage las alle
  älteren Trades. Mit 12 Mio. gleichmäßig verteilten Trades (Cloud): Verbinden 0,5 statt 4,3 s, Laden des Tages (564.192 Trades) 1,1
  statt 3,1 s, beides vorher wachsend mit der Tabelle. Speichern (Bündel von 5) p50 2,8 ms, p95 4,0 ms,
  gemessen mit der Zählung einmal je Sekunde; offene Zeilen kommen jetzt wie oben dazu.
- **Ende:** Was bis zum Ende angekommen ist, wird noch gespeichert, auch wenn das letzte Bündel lange brauchte. Gab es Störungen, wird
  die Börse am Ende gefragt, ob Trades fehlen. `complete` im Bericht sagt, ob alles da und gespeichert ist; sonst endet das Programm
  nach dem Bericht mit Exit 2. Vorher konnte beides still fehlen.
- **Mehrere Schreiber:** Bewegt ein anderer den Cursor, wird nichts gespeichert, neu gelesen und wiederholt. Zwei Rust-Schreiber mit
  denselben 3.000 Trades, dann dieselben zwei neben Pythons `ingest_trade` (je ein Lauf, Cloud): jeder Trade und jede Arbeitszeile genau
  einmal, keine Lücke offen, Zähler richtig. Dabei 26 und 367 Wiederholungen, gedacht ist also ein Schreiber.
  Füllen zwei zusammen eine Lücke, wird ihr Vorfall geschlossen, und fremde Trades kommen über einen Neuaufbau in beide Zustände.
- **Nach der Prüfung durch ChatGPT (24.12.) behoben:** Der Speicher wird über einen eigenen Thread gefragt. Kommt 10 s keine Antwort
  (90 s beim Laden), obwohl die Verbindung offen ist, wird er verlassen und neu verbunden; der Server beendet eine Transaktion, die
  10 s stillsteht. Die Lücke direkt vor den zwei Tagen steht im Fortschritt und wird nachgeholt. Liegen Trades hinter dem Cursor, die
  ein anderer ohne Cursor gespeichert hat, entsteht wie in Python ein Vorfall, und es geht weiter. `trades.jsonl` enthält die Trades
  ab dem Tag des Starts, nicht mehr die ganze Tabelle.
- **Dritte Prüfung (24.12.) behoben:** Am Ende wird die Börse immer gefragt, auch ohne gemeldete Störung (eine Verbindung kann
  kurz still sein, ohne als verloren zu gelten). Die höchste Nummer, die der Stream gezeigt hat, bleibt geschuldet: Eine Überlastung
  gilt erst als vorbei, wenn sie nachgeholt ist. Was nach einer Überlastung nachgeholt wird, steht auch in `stream.txt`; ausgelassene
  Trades zählen nicht in die Rechenzeit. `durable_through` verspricht vor einem Neuaufbau nicht mehr, als der gesicherte Zustand
  hat. Ein verlassener Speicher-Thread schreibt nichts mehr fest; höchstens vier dürfen gleichzeitig warten, und ein neuer
  Verbindungsaufbau hält das Rechnen höchstens 10 s auf (vorher 90 s).
- **Vierte Prüfung (24.12.) behoben:** Ohne Antwort der Börse auf die Frage am Ende, oder ohne ersten Trade, heißt ein Lauf nicht
  mehr vollständig (Exit 2). Die Überlastung endet auch bei einer Abfrage, die dem Strom hinterherläuft (siehe „Volle Warteschlange").
  Während ein Rückstand gespeichert wird, liest das Programm nach jedem Bündel wieder Nachrichten und schreibt jede Sekunde eine
  Lage; vorher wartete beides, bis der ganze Rückstand gespeichert war. Rechenzeit zählt nur für Trades, die direkt aus dem Strom
  in den Zustand gingen. Nachgeholte Trades werden vor dem Speichern geprüft wie die des Stroms. Trades eines anderen Schreibers vor dem eigenen ersten kommen über einen Neuaufbau in beide
  Zustände; eine alte Wiederholung vor dem Anker öffnet keine Lücke zwischen sich und dem Anker. Sie selbst steht bis zum nächsten
  `heal` als einzelne Nummer in `open_gaps`, weil nur der Speicher weiß, ob er sie schon hatte. Das `heal` kommt frühestens 5 s nach
  dem vorigen und zusammen mit einer Sekunden-Lage, also meist binnen 6 s; es kommt später, solange ein Bündel gespeichert oder die
  Börse gefragt wird (je Frage bis zu 10 s). Das kostet einen
  Neuaufbau; die Börse wird nach dieser Nummer nicht mehr gefragt, seit die Reparatur auslässt, was der Speicher bestätigt hat.
  Ein verlassener Speicher-Thread beginnt kein Festschreiben mehr (Prüfen und Beginnen sind ein Schritt). Ein Festschreiben, dessen
  Antwort ausbleibt, wird wiederholt und zählt einmal. Hängen vier Verbindungen länger als 90 s, endet das Programm mit dieser
  Meldung. Ein neuer Aufbau hat 10 s, um die Datenbank zu erreichen, und eigene 90 s, um den Fortschritt zu lesen. Beim Schließen von
  Vorfällen darf jede der drei Anweisungen 2 s dauern, zusammen also bis zu 6 s; sonst bleiben sie offen, und das Bündel wird
  trotzdem gespeichert. Ein Vorfall, den inzwischen jemand
  für nicht reparierbar erklärt hat, bleibt so. Was die Datenbank nie annimmt (verletzte Regel, falscher Wert), beendet das
  Programm mit dem Grund. Ein Cursor ohne Nummer zählt wie in Python. Messreihen wachsen nicht mehr mit der Laufzeit: Ab rund einer
  Million Werten zählt jeder zweite, dann jeder vierte; Anzahl und Höchstwert bleiben genau.
- **Nachprüfung der vierten Prüfung (24.12.) behoben:** Die Frage am Ende zählt nur, wenn ihre Antwort das Ende zeigt: weniger
  Trades als gefragt, kein liegengebliebener Trade des Stroms dahinter, und nichts mehr geschuldet, was der Strom gezeigt hat.
  Sonst wird weitergefragt, in jedem der höchstens 20 Durchgänge neu, und nur die neueste Antwort zählt. Vorher galt ein Lauf
  als vollständig, wenn eine volle Seite kam und die liegengebliebenen Trades des Stroms daran anschlossen; was hinter diesen
  kam, hatte niemand gefragt (nachgestellt mit dem ganzen Programm: Exit 0, obwohl die letzten Trades fehlten). Liegengebliebene Trades
  gehen auch ohne Antwort der Börse hinein, wenn sie direkt anschließen (siehe „Volle Warteschlange"); vorher blieb das Programm
  überlastet, solange die Börse sie nicht selbst zeigte. Was die Datenbank für immer ablehnt, beendet das Programm jetzt auch
  beim Lesen (Start, Neuaufbau) und bei einem neuen Verbindungsaufbau nach einer verlassenen Verbindung; vorher versuchte es
  das endlos weiter. Jeder wartende Trade hat eine eigene Ankunft für `arrival_to_stored_ms`: aus dem Strom den Moment des
  Lesens, nachgeholt den Moment des Nachholens. Vorher bekamen nachgeholte Trades die Ankunft der nächsten gelesenen Nachricht,
  die schon Sekunden gewartet haben konnte.
- **Zweite Nachprüfung der vierten Prüfung (24.12.) behoben:** Eine volle Reihe liegengebliebener Trades (1.000), die direkt an
  den letzten bekannten anschließt, geht hinein, bevor der nächste Trade des Stroms dazukommt. Vorher verdrängte dieser den
  vordersten, die Reihe schloss nicht mehr an, und die Überlastung endete erst mit der Börse; ebenso ging die Reihe bei einem
  Sprung in der Nummernfolge oder einer Wiederholung verloren. Für das Urteil am Ende zählt die neueste Antwort der Börse, wer
  auch gefragt hat: auch die Nachfrage, die der Kern beim Speichern selbst stellt. Vorher zählte nur die Antwort auf die eine
  Frage am Ende; ging die gute Antwort im letzten der 20 Durchgänge an den Kern, endete ein vollständiger Lauf mit Exit 2. Ein
  neuerer Trade eines anderen Schreibers macht das Ende wieder unbekannt. Ein Trade, den der Leser gelesen hat und wegen der
  vollen Nachrichten-Warteschlange nicht weitergeben konnte, gehört zum Lauf: Solange er nicht gespeichert ist, heißt der Lauf
  nicht vollständig. Vorher fehlte er still, wenn danach kein Trade mehr kam und die Abfrage der Börse ihn am Ende noch nicht
  zeigte (Exit 0).
  Liegengebliebene Trades, die nach einer Reparatur hineingehen, tragen die Zeit an deren Ende, nicht an deren Anfang.
  `arrival_to_stored_ms` misst jetzt von dem Moment, ab dem ein Trade hier verfügbar war (aus dem Strom das Lesen, nachgeholt die
  Antwort der Börse auf die Millisekunde, auch über mehrere Seiten und beim Start), bis der Speicher das Bündel festgeschrieben
  und seinen Fortschritt genannt hat. Vorher bekamen alle Seiten einer Nachholung dieselbe späte Ankunft, und eine Nachfrage bei
  der Börse nach dem Festschreiben zählte als Speicherzeit mit. Ein falsches Passwort, eine fehlende Rolle, Datenbank oder ein
  fehlendes Schema (SQLSTATE-Klassen 28, 3D, 3F) beenden das Programm mit dem Grund; vorher versuchte es jede Sekunde neu.
- **Hinweise eines zweiten Prüfers (DeepSeek, 24.12.) geprüft:** Beim Verbinden und beim Laden haben auch die ersten Abfragen
  die lange Grenze von 60 s. Vorher hatten sie nur 5 s: An einer Tabelle, die länger gesperrt oder sehr träge war, kam der
  Speicher nicht hoch und konnte nicht laden (nachgestellt mit einer 7 s gesperrten Tabelle). Am Ende eines Laufs wird auch die
  eine Meldung gelesen, die der Leser hinter einer vollen Reihe von Nachrichten noch abgeben wollte; vorher fehlte genau diese
  verlorene Verbindung im Bericht. Kein Fehler: Ein Trade mit höherer Nummer und früherer Handelszeit bleibt wie in Python als
  verspätet draußen. Ein Neuaufbau rechnet in Nummernfolge und käme zum selben Ergebnis, deshalb löst so ein Trade keinen aus.
- **Dritte Nachprüfung der vierten Prüfung (24.12.) behoben:** Zwei Fehler hatte die Korrektur davor selbst eingeführt. Erstens:
  Fehlte zwischen dem letzten bekannten Trade und den liegengebliebenen genau einer und brachte ihn der Strom verspätet doch
  noch, wurde er verworfen, und die Überlastung dauerte, bis die Börse ihn zeigte. Jetzt geht er hinein (siehe „Volle
  Warteschlange"). Zweitens: Für das Urteil am Ende wurde die höchste gelesene Nummer mit dem Stand der Lagen verglichen. Ein
  letzter Trade mit früherer Handelszeit als sein Vorgänger wird gespeichert, kommt aber nie in eine Lage; so ein Lauf endete mit
  Exit 2, obwohl nichts fehlte (nachgestellt mit dem ganzen Programm). Jetzt zählt, was gespeichert ist. Das Ende eines Laufs ist
  eindeutig (siehe „Live-Empfang"): Vorher las der Leser weiter, während der Lauf seine letzten Nachrichten holte. Ein Trade
  konnte gelesen und noch nicht vermerkt sein, spätere Nachrichten konnten noch dazukommen, und eine Meldung, mit der der Leser
  hinter der vollen Reihe wartete, konnte fehlen. Hat der Leser nicht aufgehört, wenn der Lauf zuletzt nachsieht, etwa weil er
  auf einen Server wartet, der nicht antwortet, heißt der Lauf nicht vollständig (`reader_stopped` im Bericht); der Lauf wartet
  mindestens 30 s auf ihn. Statt der höchsten gelesenen Nummer zählen die
  kleinste und die größte, die der Leser nicht weitergeben konnte. Liegt die kleinste vor dem ersten gespeicherten Trade, holt
  sie niemand nach, und der Lauf heißt nicht vollständig; vorher blieb das unbemerkt. Ist der Speicher am Ende nicht lesbar,
  wird der Bericht trotzdem geschrieben (`error`, `trades` ohne Zahl, `complete` falsch, Exit 2). Vorher endete der Lauf ohne
  Bericht, auch wenn die Datenbank nur in diesem Moment fehlte (Hinweis eines dritten Prüfers, Opus).
- **Vierte Nachprüfung der vierten Prüfung (24.12.) behoben:** Ein Fall blieb, in dem ein gelesener Trade fehlen und der Lauf
  trotzdem vollständig heißen konnte: Während einer Überlastung und während des Aufholens nach einem Neustart verwarf der
  Rechenkern jeden Trade, der nicht neuer war als der letzte bekannte, ohne Vermerk. Liegt so ein Trade vor dem ersten
  gespeicherten, holt ihn niemand nach. Beispiel: Gespeichert ist nur Trade 101, nach dem Neustart antwortet die Börse zuerst
  nicht, der Strom bringt die 100 (nachgestellt mit dem ganzen Programm: Exit 0 und `complete`, obwohl die 100 in der Datenbank
  fehlte). Jetzt geht er mit Platz hinein und wird gespeichert, ohne Platz steht er in `left_out` (siehe
  „Volle Warteschlange"). Der Fehler war älter als die Korrekturen dieser Runde. Dazu: Eine Nachricht, deren Lesen vor dem Ende
  des Laufs begann und erst danach zurückkam, gibt der Leser nicht mehr weiter. Beim Verbindungsaufbau zählt für das Begrüßen
  nur noch die Zeit, die nach dem Verbinden übrig ist. Die Ankunft für `arrival_to_stored_ms` gehört jetzt auch dann dem Trade der
  Nachricht, wenn hinter ihm liegengebliebene Trades mit hineingehen; vorher bekam er in diesem Fall den Moment, ab dem er
  verfügbar war, und der kann um die Wartezeit vor dem Verarbeiten später liegen. Die 30 s am Ende sind die Zeit, die der Lauf
  mindestens auf den Leser wartet, keine Grenze für den Leser (siehe „Live-Empfang").
- **Fünfte Nachprüfung der vierten Prüfung (24.12., „Runde 5") behoben:** Wieder blieb ein Fall, in dem ein Trade fehlen und der
  Lauf trotzdem vollständig heißen konnte, und er war älter als die Korrekturen dieser Runde. Der Speicher nennt Lücken nur ab
  dem Anfang seines Fortschritts, und der wird bei jedem neuen Verbindungsaufbau neu bestimmt (zwei Tage vor dem neuesten
  Trade). Ein Neuaufbau der Zustände übernahm diesen Fortschritt ganz: Lag eine bekannte Lücke nun vor dem Anfang, war sie weg.
  Beispiel: Gespeichert sind 100, 102 und 103, die ersten beiden zwei Tage älter als die 103, die 101 fehlt. Die erste
  Nachfrage scheitert, die 104 wird gespeichert, die zweite Nachfrage liefert die 101, aber ihr Festschreiben scheitert, und
  die Verbindung wird verworfen. Neu gelesen beginnt der Fortschritt bei 103 (nachgestellt mit dem ganzen Programm und
  PostgreSQL: Exit 0 und `complete`, `open_gaps` leer, obwohl die 101 fehlte und die Börse sie schon geliefert hatte). Jetzt
  bleibt eine Lücke offen, die der Speicher nicht mehr nennt, bis er ihre Trades bestätigt hat, und sie wird weiter
  nachgefragt (siehe `open_gaps`): Derselbe Ablauf endet mit Exit 2 und der Lücke im Bericht, oder mit der gespeicherten 101,
  sobald die Börse wieder antwortet. Zwei kleinere Punkte hatte die Korrektur davor selbst eingeführt. Erstens: Ging während
  einer Überlastung ein verspäteter oder wiederholter Trade hinein, folgten ihm die liegengebliebenen Trades nicht, obwohl
  Platz war und sie anschlossen; sie warteten auf den nächsten neuen Trade oder die nächste Reparatur. Jetzt gehen sie hinter
  ihm hinein (siehe „Volle Warteschlange"). Zweitens war nicht gesagt, welcher Moment am Ende eines Laufs entscheidet. Jetzt
  steht es da: der, den der Leser direkt nach dem Lesen festhält (siehe „Live-Empfang"); am Programm ändert das nichts.
  Berichtigt in dieser Beschreibung: was eine unlesbare Nachricht bedeutet, wann der Anfang des Fortschritts wandert, und die
  30 s am Ende. Vier Tests gehen stärker nach der Reihenfolge dessen, was geschah, und weniger nach der Stoppuhr (ganz ohne
  feste Zeiten sind drei davon nicht, siehe sechste Nachprüfung): Das Lesen über
  das Ende des Laufs hinweg wird hergestellt (eine Nachricht in zwei Hälften, vor und nach dem Ende), statt darauf zu hoffen;
  „gespeichert" wird an beiden gemessenen Werten und an der Antwort des Speichers geprüft; das Ende des Lesers nennt der Leser
  selbst; mehrere ausgelassene Trades liest der Leser wirklich. Der Test mit der Börse, die nicht antwortet, braucht keinen
  Port mehr, an dem niemand lauschen darf.
- **Sechste Nachprüfung der vierten Prüfung (25.12., „Runde 6") behoben:** Zum ersten Mal fand der Prüfer keinen Ablauf mehr, in
  dem ein gelesener Trade fehlt und der Lauf trotzdem vollständig heißt. Zwei Fehler blieben in der Reparatur von Lücken, beide
  von der Korrektur davor eingeführt, beide ohne Verlust von Trades. Erstens: Hatte eine Reparatur Trades nachgeholt und der
  Speicher sie bestätigt, scheiterte aber danach der Neuaufbau der Zustände (der Speicher gab seine Trades gerade nicht heraus),
  begann jede weitere Reparatur dieselbe Lücke wieder bei ihrem ersten Trade. Dieselbe Frage ging noch einmal an die Börse,
  dieselben Trades noch einmal an den Speicher (dort als doppelt gezählt), die Liste des Bestätigten wuchs mit jeder Runde, und
  bei einer Lücke über 1.000 Trades kam hinter der ersten Seite nichts voran. Jetzt beginnt die Nachfrage beim ersten Trade
  der Lücke, der nicht bestätigt ist, Bestätigtes wird nicht noch einmal gespeichert, und jede Nummer steht höchstens einmal in der Liste. Die Lücke
  bleibt bis zum Neuaufbau eine der Zustände (`open_gaps`, `repair_pending`). Zweitens: Eine Reparatur ließ ein Festschreiben
  nur gelten, wenn der Speicher danach auch sagte, wie weit er reicht. Blieb nur diese Auskunft aus, galt der Trade als
  unbestätigt. Lag seine Lücke vor dem Anfang des Fortschritts und lieferte die Börse ihn nicht noch einmal, blieb sie für
  immer offen: Exit 2, obwohl nichts fehlte. Jetzt zählt die Antwort auf das Festschreiben; wie weit der Speicher reicht, fragt
  der Neuaufbau danach. Für wartende Trades bleibt es, wie es war: Ohne die Auskunft warten sie weiter und gehen noch einmal an
  den Speicher, sie hängen nicht an der Börse. Der Test mit PostgreSQL zur fünften Nachprüfung konnte ewig warten, wenn der Lauf
  früh endete, und hielt TIMs Sperre nach der Uhr, mit einer halben Sekunde Reserve. Jetzt wartet er je Schritt höchstens 30 s,
  hält die Sperre, bis die Datenbank das Festschreiben beendet hat (abgelesen an den wartenden Sperren), und zeigt in beiden
  Fassungen, dass der Fortschritt hinter die Lücke gewandert ist. Zwei Tests des Lesers belegen jetzt, was sie voraussetzen: Vor
  der geteilten Nachricht beantwortet der Leser ein Ping, und das tut er mit seinem nächsten Lesen, also war dieses Lesen
  rechtzeitig unterwegs; beim Server, der nicht antwortet, wird nachgesehen, dass der Leser ihn erreicht und begrüßt hatte.
  „Bald nach dem Ende" heißt dort jetzt binnen 2 s statt 300 ms (ohne das Ende wären es 5 und 10 s). Berichtigt in dieser
  Beschreibung: die unlesbare Nachricht vor dem ersten bekannten Trade, die Antwort der Börse mit einer unlesbaren Zeile, wann
  der Anfang des Fortschritts zurückgeht, was eine Wiederholung in der Datenbank ändert, und die Aussage zur Stoppuhr in der
  fünften Nachprüfung. Nicht geändert, weil kein Fehler: Eine Antwort mit einer unlesbaren Zeile wird weiter ganz verworfen
  (siehe Grenzen). Die untere Schranke im Test zu „gespeichert" beruht weiter auf einer festen Wartezeit der nachgestellten
  Börse; die kann nicht zufällig unterschritten werden.
- **Bleibt als Grenze:** „Vollständig" heißt: alles, was die Börse bis zur Frage am Ende gezeigt hat, und alles, was der Leser bis
  zum Ende des Laufs gelesen hat; gelesen heißt, vor dem Ende vom Leser festgehalten (siehe „Live-Empfang"). Zeigt ihre Abfrage einen Trade
  noch nicht und kam er auch nicht über den Stream, kann das Programm ihn nicht kennen. Das gilt auch nach einer Antwort mit
  einer unlesbaren Zeile: Sie wird ganz verworfen, mit ihren lesbaren Trades (`rest_failed`), denn ein Teil von ihr sagte nicht,
  wo sie endet. Zeigt die Börse diese Trades danach nicht mehr, kennt das Programm sie nicht. Dauernd mehr Trades, als gespeichert werden
  können, halten das Rechnen auf. Während einer Überlastung wird eine Wiederholung aus dem Strom nur mit dem Bekannten verglichen,
  wenn sie nicht neuer ist als der letzte bekannte Trade und Platz in der Warteschlange ist; sonst bleibt ein Widerspruch darin
  unbemerkt. Ob ein ausgelassener Trade gespeichert ist, sagt allein der Fortschritt des Speichers, und der behauptet nichts über
  Trades vor seinem Anfang (er reicht zwei Tage zurück). Ein ausgelassener Trade davor gilt deshalb als nicht gespeichert, auch
  wenn die Datenbank ihn hat, etwa bei einer Wiederholung: Der Lauf endet dann mit Exit 2, obwohl nichts fehlt. Der Anfang des
  Fortschritts rückt nicht von selbst nach: In einer bestehenden Verbindung liegt er nie später als beim Verbinden, auch über
  mehr als zwei Tage. Früher kann er liegen: Hat die Tabelle vor ihm nichts und wird ein älterer Trade gespeichert, beginnt der
  Fortschritt bei diesem. Erst nach einem neuen Verbindungsaufbau (Fehler der Datenbank, ausgebliebene Antwort) liegt er zwei Tage
  vor dem dann neuesten Trade. Ein früh ausgelassener und später nachgeholter Trade kann danach vor dem Anfang liegen und gilt
  dann als nicht gespeichert (aus dem Code gefolgert, nicht nachgestellt). Nach einzelnen Nummern fragt das Programm den Speicher
  nicht. Dasselbe gilt für eine Lücke, die der Speicher nicht mehr nennt: Sie schließt nur die eigene Bestätigung. Hat ein
  anderer Schreiber sie gefüllt, oder kam das eigene Festschreiben an und nur seine Antwort nicht, bleibt sie offen, bis die
  Börse den Trade noch einmal liefert und der Speicher ihn bestätigt (an den gespeicherten Trades ändert das nichts, nur die
  Zähler für empfangene und doppelte Trades steigen). Antwortet die Börse
  bis zum Ende nicht, endet der Lauf mit Exit 2, obwohl nichts fehlt. Ein neu gestartetes Programm weiß von so einer Lücke
  nichts: Es kennt, was der Fortschritt beim Start nennt, also zwei Tage und die Lücke direkt davor.
  Solange die Datenbank nicht antwortet, steht das Rechnen: bis zu 10 s je Frage, bei einem
  neuen Aufbau bis zu 10 s für das Erreichen und bis zu 90 s für das Lesen des Fortschritts. Hängende Verbindungen lassen sich nicht
  beenden, nur zählen. Verbindet sich ein Speicher-Thread nach einem Fehler selbst neu, läuft auch das Lesen des Fortschritts in
  den 10 s der Frage; reicht das auf einer großen Tabelle nicht, wird er verlassen, und erst der neue Thread hat die eigenen 90 s
  (einmal 10 s zusätzlich). Ein Vorfall, dessen Schließen zu lange dauerte, bleibt offen; das Programm versucht es nicht noch einmal.
  Für Trades, die während einer Überlastung liegen blieben, zählt `arrival_to_stored_ms` erst ab dem Moment, in dem sie in den
  Zustand gingen; die Wartezeit davor fehlt in dieser Messreihe (die Lagen dieser Zeit zeigen `overloaded`).
  Ein Festschreiben, das beim Verlassen schon begonnen hatte, kann noch ankommen; dann gilt der Fall der ausgebliebenen Antwort.
  Mehrere Schreiber gleichzeitig sind nur für die geprüften Fälle belegt; dass ein fremder neuerer Trade das Ende wieder
  unbekannt macht, hat keinen eigenen Test. Die Ankunft nachgeholter Trades ist nur auf eine Millisekunde genau.
  Trades, die eine Reparatur (`heal`) in eine Lücke nachholt, speichert die Reparatur selbst; sie stehen nicht in
  `arrival_to_stored_ms`. Von einem Verbindungsabbruch erfährt der Rechenkern nichts: Die Lage heißt danach noch bis zu 15 s
  `OK`, dann `VERZUG`, und die Fenster bleiben nach Pythons Regel `complete`, bis ein Trade die Lücke zeigt. Der Test zur
  gesperrten Tabelle belegt mehr als 5 s Geduld bei den ersten Abfragen, nicht die vollen 60 s. Dass der Lauf das Ende des Lesers
  vor seiner eigenen Uhr bemerken kann und dann normal endet, hat keinen eigenen Test; ebenso wenig, dass beim Verbindungsaufbau
  die Zeit des Verbindens von der Zeit für das Begrüßen abgeht (ein langsames Verbinden lässt sich im Test nicht herstellen).
  Den verspäteten Trade ohne Platz in der Warteschlange belegen Tests im Rechenkern und im Empfänger, keiner mit dem ganzen
  Programm. Dass der Leser zwischen dem Lesen und dem Festhalten des Moments aufgehalten wird, lässt sich im Test nicht
  herstellen; hergestellt wird nur das Lesen, das über das Ende hinweg dauert. Die liegengebliebenen Trades hinter einem
  verspäteten belegt ein Test im Rechenkern, keiner mit dem ganzen Programm. Dasselbe gilt für die beiden Korrekturen der
  sechsten Nachprüfung (bestätigte Reparatur bei gescheitertem Neuaufbau, bestätigtes Festschreiben ohne Auskunft über den
  Fortschritt): Mit PostgreSQL müsste die Datenbank dafür genau zwischen zwei aufeinanderfolgenden Fragen ausfallen; das ist
  nicht nachgestellt.
  Beendet ein dauerhafter Fehler der Datenbank den Lauf mittendrin, gibt es keinen Bericht, nur die Fehlermeldung und Exit 2.
- Nicht belegt: mehr als 12 Mio. Trades, volle Platte, Stromausfall.

## Einsatz in TIM (Schalter `TIM_TRADE_RECEIVER`, 25.12.2026)

Auftrag: Uzi 25.12.2026 „wir schalten heute auf rust um". Gebaut ist der Schalter samt Rückweg. Eingeschaltet wird er am Mac
nur auf Uzis eigenes Wort.

- **Schalter:** Umgebungsvariable `TIM_TRADE_RECEIVER` mit dem absoluten Pfad der gebauten Datei `tim-receiver`. Nicht gesetzt
  oder leer: TIM empfängt wie bisher über denselben Stream-Client (im Messprotokoll ist nur das Schreiben der Zeile in eine eigene Methode gezogen). Gesetzt: `main.py` startet statt des eigenen
  Stream-Clients das Programm als Kindprozess (`src/data_ingestion/rust_receiver.py`), mit
  `symbol=<Symbol> store=postgres database=<Name von TIMs Datenbank> service=1`. Die Adresse der Datenbank bekommt es nur
  über seine Umgebung (`TIM_ENGINE_DATABASE_URL`), nie als Argument, und sonst nichts aus TIMs Umgebung. Ist der Lückenfüller
  abgeschaltet (`gap_background_fill`), bleibt der Schalter ohne Wirkung und das Log sagt es.
- **Was Rust übernimmt:** Empfang und Speichern der Roh-Trades (`agg_trades`, Arbeitszeilen, Cursor, Lücken-Vorfälle, Zähler).
  Alles dahinter bleibt Python und liest wie bisher aus der Datenbank: Arbeiter, Kerzen, Orderflow, Lückenfüller, Dashboard.
- **Im Einsatz lässt der Speicher weg, was Pythons Speicher nicht tut** (`database=`): keine Hilfstabelle, kein Schließen von
  Vorfällen, kein Zurücklesen gespeicherter Trades, und das Programm holt keine Lücken des Speichers nach. Eine Lücke im Strom
  bis 1.000 Trades fragt es wie bisher einmal vor dem nächsten Trade nach. Ohne Antwort, oder bei einer größeren Lücke, geht
  der Trade hinein und der Vorfall steht wie bei Python als `OPEN` da (Cursor `GAP_DETECTED`). TIMs Lückenfüller füllt und
  schließt ihn und lässt die Kerzen dieser Minuten neu bauen; das täte für einen hier geschlossenen Vorfall niemand. Den Stand
  des Cursors liest der Speicher in jeder Transaktion neu, er schreibt also nie einen überholten Zustand zurück. Die offenen
  Arbeitszeilen zählt er in zwei Teilen wie Pythons `_active_depth` (die Zeilen in Quarantäne höchstens alle 30 s neu), weil
  eine Zählung in einem Stück an Millionen wartender Zeilen vorbei müsste. `database=` zusammen mit einer nachgestellten
  Börse (`ws=`, `http=`) geht nur für Namen, die mit `tim_engine_test` beginnen.
- **Dienst (`service=1`):** läuft ohne Ende und schreibt keine Dateien. Nach jeder Minute, in der etwas gespeichert wurde, geht
  eine JSON-Zeile auf stdout; TIM hängt sie an `data/operational/ingest_latency.jsonl` an (`"writer": "rust"`). Der Dienst
  endet von selbst, sobald der Prozess weg ist, der ihn gestartet hat (Prüfung jede Sekunde), und lässt sich ohne einen
  solchen Prozess nicht starten.
- **Überwachung in Python:** Dem Programm wird nichts geglaubt, was der Cursor nicht zeigt. TIM liest ihn jede Sekunde und gibt
  ihn ans Dashboard (`cursor_trade_id`, `recovery_state`, `last_raw_persisted_at`); `system_health["trade_receiver"]` nennt
  `rust` oder `python (<Grund>)`.
  - Steht der gelesene Cursor 120 s still, wird das Programm beendet und Python übernimmt, ohne neuen Versuch. Das gilt
    auch, wenn die Börse oder das Netz so lange nichts liefert (Python hätte dann ebenfalls nichts gespeichert), und für den
    Start des Programms: Die 120 s laufen ab dem Start, und bis zum ersten gespeicherten Bündel verbindet es sich, liest den
    Stand und holt nach.
  - Lässt sich der Cursor im Lauf nicht lesen, wird nicht geurteilt: TIMs eigene Verbindungen können belegt sein, während das
    Programm speichert, und ein Python, das die Datenbank nicht erreicht, würde auch nicht speichern. Diese Zeit zählt
    nicht mit, die Zeit davor schon (bis 27.12.2026 begannen die 120 s danach neu; einzelne ungelesene Cursor hätten ein
    stehendes Programm so für immer gehalten).
  - Endet das Programm von selbst, wird es nach einer Pause neu gestartet (2 s, dann 4, 8 und 16 s), höchstens fünfmal in
    zehn Minuten.
  - Kein Start, wenn der Pfad nicht absolut ist oder keine ausführbare Datei nennt, wenn es keinen Cursor gibt, wenn er sich
    in sechs Versuchen nicht lesen lässt oder wenn er älter als 300 s ist: Einen längeren Ausfall holen Pythons Empfang und
    der Lückenfüller nach. In den 300 s steckt auch TIMs eigener Start (am Mac standen die Aufnahmen bei Neustarts zwischen
    20 und 197 s, gemessen 25.12.2026 über 30 Stunden).
  - Nie zwei Schreiber aus einem laufenden TIM:
 Python beginnt erst, wenn das Programm beendet und abgeholt ist (SIGTERM, nach 5 s SIGKILL).
    Zurück ebenso: Rust beginnt erst, wenn Pythons Empfang samt seinem letzten Schreiben beendet ist. Wird TIM hart beendet (`kill -9`), bemerkt das Programm
    das erst in seiner Hauptschleife; ein neu gestartetes TIM kann dann kurz neben ihm schreiben. Die Sperre und der Cursor
    in jeder Transaktion halten die Daten dabei heil.
  - **Von Python zurück zu Rust** (seit 28.12.2026, vorher nur mit einem Neustart von TIM): Während Python empfängt, liest TIM
    den Cursor weiter jede Sekunde. War er 10 Minuten ohne Unterbrechung in Ordnung, endet Pythons Empfang und Rust wird
    neu gestartet, mit denselben Prüfungen wie sonst. In Ordnung heißt: Er lässt sich lesen, sein neuester Trade ist an der
    Börse höchstens 15 s alt, es ist keine Lücke offen (`recovery_state` = `NORMAL`) und das Programm ist ausführbar.
    Ein einziger anderer Stand beginnt die 10 Minuten neu; Zeit, in der sich der Cursor nicht lesen lässt, zählt nicht mit. Gibt Rust wieder auf, bevor es eine Stunde lief,
    verdoppelt sich die Wartezeit bis höchstens 2 Stunden; nach einer Stunde Lauf gelten wieder 10 Minuten.
    Das gilt auch, wenn Rust beim Start von TIM wegen eines zu alten Cursors gar nicht begann. Handelt die Börse über
    längere Zeit seltener als alle 15 s, bleibt Python: Dann ist die Lage nicht zu beurteilen. Ebenso, solange irgendeine
    Lücke offen ist, auch eine alte, die der Lückenfüller nicht schließen kann (Grenzen in `DATENLUECKEN_NACHHOLEN.md`).
    Was die Rückkehr aufhält, steht höchstens alle 10 Minuten im Log. Endet Pythons letztes Schreiben nicht binnen 60 s,
    empfängt Python weiter und die ruhige Zeit beginnt neu.
- **Rückweg von Hand:** Variable entfernen, TIM neu starten.
- **Schutz:** `database=` nimmt nur eine Datenbank auf demselben Rechner mit genau diesem Namen, und nur mit der Adresse aus
  `TIM_ENGINE_DATABASE_URL`; die Adresse der Testdatenbank gilt dafür nie. Die Verbindungen heißen `tim-receiver`
  (`pg_stat_activity`).
- **Unterschiede zu Pythons Empfang:**
  - Die Zähler `reconnect_total`, `parse_error_total`, `recovery_state_event_total`, `recovery_complete_total`,
    `persistence_error_total`, `rejected_total`, `reject_reason:*` und `gap_deferred_to_background_total` pflegt niemand.
    Unlesbare Nachrichten zählt das Programm nur für sich. `TIM_BINANCE_WS_URL` gilt für Rust nicht: Es nimmt seine feste Adresse.
  - Minutenzeile: `trades` und die Zeiten zählen nur Trades aus dem Strom; nachgeholte stehen als `fetched_trades` ohne Zeiten.
    `receive_to_start`, `start_to_connection`, `connection_to_lock` und `lock_to_commit` sind `null`, dafür gibt es
    `receive_to_commit`. `failed_trades` und `duplicate_trades` misst das Programm nicht: TIM schreibt dafür `null` (nicht
    gemessen), nicht 0. Ein Trade, den der Strom nach einer Überlastung noch einmal bringt,
    zählt als Trade mit Zeiten. Die angebrochene Minute geht beim Beenden verloren. Wechselt der Schreiber, kann eine Minute zwei
    Zeilen haben.
  - `source_to_store_latency` nennt bei Rust den neuesten Trade eines Bündels, in Pythons Bündelweg den ältesten.
  - Nach einer Lücke im Strom über 1.000 Trades geht Rust sofort live weiter und überlässt sie dem Lückenfüller. Python holt
    zuerst bis zu 60 s in Reihenfolge nach.
  - Beim Start holt Rust alles seit dem Cursor in Reihenfolge von der Börse, ohne Vorfall; darum die Grenze von 300 s.
  - Die Lagen des Rust-Kerns werden gerechnet und an niemanden ausgegeben.
- **Messung an TIMs Datenbank** (25.12.2026, nur lesend, PostgreSQL 18.4, 154 Mio. Roh-Trades, 77 Mio. Arbeitszeilen): Die
  Abfragen beim Start dauern zusammen unter einer Sekunde. Die Suche nach schon vorhandenen Arbeitszeilen lief über die Nummer
  des Trades, wofür TIMs Tabelle keinen Index hat; sie läuft jetzt wie in Python über den Schlüssel.
- **Nachweis:**
  - `tests/test_rust_receiver.py` (läuft in der CI, ohne Rust und Datenbank; ein kleines Programm steht für das Rust-Programm):
    Adresse nur in der Umgebung, Cursor und Minutenzeile kommen an, fünf Starts mit Pausen und dann Übergabe, Neustart nach
    einem Ende, Stillstand führt zum Beenden (auch eines Programms, das nicht hört) und zur Übergabe, ein nicht lesbarer Cursor
    führt zu keinem Urteil, kein Start ohne Datei, frischen Cursor oder Antwort, Python empfängt erst nach dem Ende von Rust
    und bei einem Stopp gar nicht, zurück zu Rust erst nach ruhiger Zeit ohne Unterbrechung und nach dem Ende von Python,
    längeres Warten nach wiederholtem Aufgeben, ohne Schalter und ohne Lückenfüller kein Rust.
  - `tests/test_store_rust.py` (nur mit gebautem Programm): 8 Zufallsfolgen ergeben im Einsatz dieselben Zeilen wie
    `ingest_trade`, ohne geschlossenen Vorfall, ohne Hilfstabelle, ohne zurückgelesenen Trade. Der Dienst setzt hinter einem von
    Python geschriebenen Cursor fort, hinterlässt dieselben Zeilen wie Python und meldet die erste Minute, sobald sie vorbei
    ist. Eine Lücke fragt er genau einmal nach und danach nie wieder, auch nicht nach einem Neustart mit offener Lücke;
    Pythons Funktionen füllen und schließen sie, während der Dienst schreibt, und der Cursor bleibt `NORMAL`. Der Dienst endet
    mit dem Prozess, der ihn gestartet hat, samt seiner Verbindungen. Ein falscher Name wird abgelehnt, bevor etwas gefragt wird.
  - `tests/test_receiver_rust.py`: unpassende Einstellungen werden abgelehnt, bevor etwas geschrieben wird.
  - Alle Speicher-Tests laufen zusätzlich gegen PostgreSQL 18 mit Passwort-Anmeldung über TCP (Cloud, 18.7).
- **Nicht belegt:** Dauerbetrieb über Tage und ein Sturmtag an TIMs Datenbank. Das Zusammenspiel mit dem laufenden Arbeiter und
  dem laufenden Lückenfüller unter Last: Die Tests rufen deren Funktionen einzeln auf. Die Übergabe an Python mit dem echten
  Stream-Client: Belegt ist die Reihenfolge, nicht das Nachholen danach. Dass ein Festschreiben des beendeten Programms noch
  ankommt, während Python schon liest, ist nicht nachgestellt; Sperre und Cursor in jeder Transaktion machen daraus doppelte
  Trades, die als doppelt gezählt werden. Unabhängig geprüft hat diesen Stand noch niemand außerhalb von Claude: ChatGPT und
  Codex waren bis 26.12.2026 gesperrt.

## Neustart mit Reserve-Aufnahme

Ein TIM-Neustart hält die Trade-Aufnahme für Sekunden an, weil der Empfänger ein Kindprozess von `main.py` ist. Fehlende
Trades holt TIM danach über die fortlaufenden Trade-Nummern nach. Orderbuch, Optionen, Liquidationen und Marktkontext sind
eigene Dienste und laufen weiter.

Wer für den Neustart eine zweite, unabhängige Aufnahme will, startet vorher eine Kopie des Empfängers im Dateimodus:

    ./tim-receiver symbol=BTCUSDT seconds=3600 out=<neuer Ordner>

Ohne `store=postgres` schreibt sie nie in TIMs Datenbank. `trades.jsonl` und `summary.json` entstehen erst am Ende des Laufs;
danach lassen sich beide Aufnahmen über die Trade-Nummern vergleichen.
