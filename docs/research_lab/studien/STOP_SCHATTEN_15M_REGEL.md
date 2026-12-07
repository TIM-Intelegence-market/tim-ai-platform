# Stop-Schatten 15m: Varianten und Auswertungsregel (eingefroren vor dem ersten Trade)

Version 1.3, 07.12.2026 (nach Prüfung durch studien-pruefer und Codex nachgebessert). Gilt ab Merge. Paket R3 des Plans "TIM bessert seine Regeln selbst nach"
(Uzi, 07.12.2026: "Go r3").

Der Stop-Schatten (`src/dashboard/stop_shadow.py`, Datei `data/journal/tim_stop_shadow_short.json`) lässt
jeden neuen Trade des 15-Minuten-Papierjournals zusätzlich mit einem engeren und einem weiteren Stop
mitlaufen. Er handelt nicht, schreibt kein Journal und ändert keine Regel. Diese Datei legt fest, was
verglichen wird und wie geurteilt wird, bevor der erste Schatten-Trade existiert. Nichts davon wird nach
Ansicht der Zahlen geändert.

## Warum der Stop und nicht der Ausstieg

Die Lernschleife prüft bisher nur Filter (Trade streichen), nie Einstieg, Stop oder Ziel. Für die erste
Regel-Variante im 15-Minuten-Fenster kamen zwei Stellen in Frage:

- Ausstieg nach Ziel 2 (wie der Läufer-Schatten auf 1h): im 15m-Journal erreichten in sechs Wochen nur
  11 von 67 Trades Ziel 2. Ein Urteil nach 30 solchen Trades käme erst nach etwa vier Monaten.
- Stop-Abstand: wirkt auf jeden Trade. Das Journal verliert sein Geld am ersten Stop (siehe unten).

Gewählt ist deshalb der Stop-Abstand, genau zwei Varianten, vorab festgelegt.

## Ehrlichkeit vorab: was schon gesehen wurde

Am 07.12.2026 gegen 00:40 Ortszeit wurde das 15m-Journal (27.10.–06.12.2026) gelesen, um die Stelle zu wählen:

- 67 geschlossene Trades, zusammen −2,20 R netto.
- Ausstiege: voller Stop 18 Trades (−21,12 R), Kosten-Stop 13 (0 R), Ungültigkeit 9 (−5,65 R),
  nachgezogener Stop 16 (+11,82 R), Break-even nach Ziel 1 5 (+3,49 R), Ziel 3 5 (+10,08 R), Zeitablauf 1 (−0,81 R).
- Zeit vom Einstieg bis zum vollen Stop: Median 55 Minuten, 7 der 18 in unter 30 Minuten.
- Stop-Abstand im Journal: 1,0 % vom Einstieg (Median; höchstens 1,4 %).
- Nach Einstiegsart, Richtung und Marktlage gezählt (nur Anzahl und Summe R).

Nicht angesehen: wie tief die Trades gegen den Einstieg liefen (`max_adverse_r`), und kein Nachspielen
anderer Stop-Abstände auf alten Trades. Die beiden Faktoren unten sind also nicht aus Ergebnissen gewählt,
sondern symmetrisch um den heutigen Stop gesetzt. Trotzdem ist die Wahl der Stelle nicht blind; jedes
Ergebnis führt deshalb höchstens zu einem Vorschlag an Uzi, nie von selbst zu einer Regeländerung.

## Die drei Linien

Für jeden zählbaren Trade laufen drei Linien mit demselben Einstieg, derselben Einstiegsminute und
denselben Zielpreisen wie im Journal:

| Linie | Stop | Zweck |
|---|---|---|
| `BASIS` | Stop des Journals | Vergleichsmaß und Kontrolle des Nachspielens |
| `STOP_ENG` | 2/3 des Abstands | Variante 1 |
| `STOP_WEIT` | 3/2 des Abstands | Variante 2 |

- Gebucht wird mit den Funktionen des Journals (`plan_journal.evaluate`, `judge_trades`): Stop zuerst,
  dann Ziele, je ein Drittel an Ziel 1, 2 und 3, Ungültigkeit am 15m-Schluss, Zeitablauf, Kosten nach
  Protokoll 1.1. In der Einstiegsminute kann nur der Stop auslösen.
- R ist das eigene Risiko jeder Linie (gleicher Geldbetrag je Trade im Risiko). Ein weiterer Stop heißt
  kleinere Position und weniger R am selben Zielpreis; ein engerer Stop heißt mehr R am Ziel und höhere
  Kosten in R. Die Kostengrenze des Journals (0,25 R) wird für die Varianten nicht neu angewandt, die
  Kosten werden voll gebucht.
- Die Schwellen des Journals rechnen im R der jeweiligen Linie: Sicherheitsnetz 0,75 R, Mindestabstand
  0,1 R beim Versetzen des Stops. Bei `STOP_ENG` greift das Sicherheitsnetz deshalb früher im Preis (bei
  rund 0,5 % Lauf statt 0,75 %), bei `STOP_WEIT` später (rund 1,125 %). Das ist gewollt: Geprüft wird
  "die Journal-Regel mit anderem Stop-Abstand", nicht ein Stop allein bei sonst gleichen Preismarken.
- Gleiches Geldrisiko heißt bei `STOP_ENG` die 1,5-fache Positionsgröße. Ob das Konto diese Größe
  tragen könnte, prüft der Schatten nicht.
- Bekannter Unterschied zum Journal, für alle drei Linien gleich: Der Schatten hat kein Chart-Modell.
  Das Sichern vor Ziel 1 kennt deshalb nur das Sicherheitsnetz (4 Stunden im Trade oder 0,75 R offener
  Gewinn gesehen); Break-even nach Ziel 1 und das Nachziehen hinter Schwüngen laufen wie im Journal.
  Darum werden die Varianten mit `BASIS` verglichen, nicht mit dem Journal. `basis_minus_journal_r` in der
  Zusammenfassung zeigt, wie weit `BASIS` vom Journal abweicht. Eine Abweichung ist erwartet und hat keine
  Schwelle; sie wird im Bericht zum Urteil genannt.
- Nach einem Ausfall wird jeder verpasste 15m-Schluss der Reihe nach beurteilt (erst die Minuten bis zum
  Schluss, dann das Urteil an diesem Schluss).
- Datenlücke: Jede Minute, auf der eine Linie verfolgt wurde (vom letzten Stand bis zu ihrem Schluss),
  muss vorhanden sein. Fehlt eine einzige, am Anfang oder mittendrin, trägt die Linie `data_gap`.
  Dasselbe gilt für die 15m-Schlüsse: Fehlt im Leben einer Linie ein 15m-Schluss, während spätere da
  sind, trägt sie `data_gap`. Über einen 15m-Schluss, der noch nicht da ist, läuft keine Linie hinaus;
  die Minuten danach warten, bis er kommt.
- Der Sonntagsbericht nennt den Tag des letzten Laufs, damit ein stehender Schatten auffällt.
- Grenzen für den Betrieb: Der Schatten folgt höchstens 160 Journal-Trades (danach beginnt er keine
  neuen, auch ohne Nachauswertung), läuft nie doppelt und hat in der Hauptschleife ein Zeitlimit von 20 s.
- Kein Blick in die Zukunft: nur geschlossene Kerzen; ein am 15m-Schluss versetzter Stop gilt ab der
  nächsten Minute.

## Stichprobe

1. Zählbar ist ein Trade des 15m-Journals (`tim_plan_journal_short.json`, Zeitrahmen 15m) mit
   `filled_at` ≥ `started_at` des Schattens (wird beim ersten Lauf einmal geschrieben), bei dem keine
   Linie eine Datenlücke (`data_gap`) trägt und der im Journal nicht ausgeschlossen wurde (`excluded`).
2. Die Stichprobe sind die ersten 40 zählbaren Trades nach Einstiegszeit. Geurteilt wird erst, wenn alle
   drei Linien dieser 40 Trades geschlossen sind. Ein älterer, noch offener Trade behält seinen Platz;
   jüngere, schneller geschlossene Trades rücken nicht vor. Erwartete Dauer bei rund 11 Trades je Woche:
   etwa vier Wochen.
3. Das Urteil speichert die Liste der 40 Trades (`base_ids`). Ein Ausschluss oder eine Datenlücke, die
   erst nach dem Urteil bekannt wird, ändert das geschriebene Urteil nicht und wird nur berichtet.
4. Trades mit Datenlücke (auch je Linie gezählt), ausgeschlossene Trades und Trades mit fehlenden
   Feldern werden gezählt und im Sonntagsbericht genannt, nicht ausgewertet.
5. Die Zustandsdatei liegt nur am Mac. Ist sie unlesbar, schreibt der Schatten nichts und beginnt nicht
   neu. Jedes Urteil wird zusätzlich als Bericht unter `docs/research_lab/berichte/` per PR festgehalten.

## Vergleich und Urteil

Für jede Variante V (`STOP_ENG`, `STOP_WEIT`), je Trade i: d_i = Netto-R(V) − Netto-R(`BASIS`).

- Kennzahl: Mittel von d über die 40 Trades.
- Band: Bootstrap über ganze Kalendertage (UTC) der Einstiegszeit, 10 000 Ziehungen, Startwert 20261207,
  zweiseitig 98,75 % (Bonferroni für 2 Varianten × 2 Auswertungen bei 5 %). Je Ziehung werden so viele
  Tage mit Zurücklegen gezogen, wie die Stichprobe hat; der Wert der Ziehung ist Summe d durch Zahl der
  gezogenen Trades. Bandgrenzen sind die sortierten Werte an den Stellen 62 und 9937 (von 0 gezählt).
- Weniger als 10 Tage in der Stichprobe: kein Urteil aus dem Band, Ergebnis `ZU_WENIG_TAGE`.
- Stresstest: dieselbe Differenz mit doppelten Kosten in allen Linien. Verdoppelt wird nur die Buchung;
  der Preis des Kosten-Stops bleibt, wo er mit einfachen Kosten stand.
- Grenze: Bei 15 bis 30 Tagen ist ein solches Band eher zu schmal, und Trades über Mitternacht hängen
  an zwei Tagen. Das Band ist deshalb streng gewählt und `BESSER` bleibt nur ein Vorschlag.

| Ergebnis | Bedingung |
|---|---|
| `BESSER` | untere Bandgrenze > 0 und Mittel im Stresstest > 0 |
| `SCHLECHTER` | obere Bandgrenze < 0 |
| `NICHT_BELEGT` | alles andere |

- Das Urteil wird einmal geschrieben, sobald die Stichprobe der 40 Trades geschlossen ist, und nicht neu gerechnet.
- Genau eine Nachauswertung mit den ersten 80 zählbaren Trades, gleiches Band. Danach endet der
  Versuch: Der Schatten beginnt keine neuen Trades mehr. Eine Verlängerung wäre eine neue Regel mit neuen Daten.
- Widersprechen sich die beiden Auswertungen, gilt die mit 80 Trades. `BESSER` nur bei 40 und nicht mehr
  bei 80 heißt `NICHT_BELEGT`.
- Bis zum Urteil zeigt der Sonntagsbericht nur den Fortschritt ("x von 40 Trades"), keine Zwischenzahlen.

## Was ein Urteil bedeutet

- 40 Trades zeigen nur große Unterschiede. `NICHT_BELEGT` heißt "nicht gezeigt", nicht "gleich gut".
- `BESSER` ist ein Vorschlag an Uzi. Eine Übernahme in die Papier-Regel braucht sein Wort und einen
  eigenen PR (Paket R5); Echtgeld bleibt davon unberührt gesperrt.
- Holdout 2025 wird nicht berührt: Es zählen nur neue Papier-Trades ab Start.
- Alle Trades stammen aus einer Marktphase von wenigen Wochen und fast nur aus einer Einstiegsart; das
  Ergebnis gilt nicht für andere Phasen.
