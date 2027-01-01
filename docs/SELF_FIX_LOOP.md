# TIM behebt einen kleinen Fehler selbst: Ablauf der Arbeiterseite

**Status: gebaut, nicht eingerichtet, nicht aktiv.** Solange `.github/auto-merge-policy.json` auf `enabled: false` steht, beginnt nichts.
Grundlage ist die Entscheidung des Inhabers vom 01.01.2027: höchstens ein Fehler am Tag, nur im Grundgerüst, rücknehmbar; eingeschaltet
wird erst nach einer Probe, einer bestandenen unabhängigen Prüfung und seinem eigenen Wort. Die Einspielstelle steht in
[`AUTO_MERGE_PLAN.md`](AUTO_MERGE_PLAN.md) und [`AUTO_MERGE_RULESET.md`](AUTO_MERGE_RULESET.md).

## Wer was darf

| Teil | Programm | Benutzer am Mac | Zugang |
|---|---|---|---|
| Veröffentlicher (ohne Modell) | `scripts/self_fix_loop.py` | eigener | Arbeiter-Token: Branch anlegen, PR öffnen und schließen |
| Prüfer | `scripts/self_fix_review.py` | eigener | Prüfer-App: nur Commit-Status |
| Erbauer (Modell) | Kommando `builder` | eigener | keiner |
| Tester (führt fremden Code aus) | Kommando `tester` | eigener, ohne Netz | keiner |
| Nachmessung | Kommando `measure` | Betreiber | nur lesend |

Die Kommandos bekommen alles über die Standardeingabe und antworten über die Standardausgabe. Es gibt keinen gemeinsam beschreibbaren Ordner.
Sie erben keine Umgebung. Laufen sie über `sudo`, kann der Veröffentlicher sie nicht hart beenden; jedes Kommando braucht deshalb eine eigene Zeitgrenze.

| Kommando | Eingabe | Ausgabe |
|---|---|---|
| `builder` | JSON: `description`, `expected_error`, `file`, `base`, `source`, `test_file` | JSON: `fix`, `test` (vollständige Dateiinhalte) |
| `tester [Datei]` | tar des Standes | JUnit-XML; ohne Datei die ganze Suite |
| `reviewer judge` | Kopfzeile JSON (`run`, `key`, `base`, `head`, `tree`, `policy`), danach git-Bundle | Kopfzeile plus `schema`, `verdict` |
| `reviewer pass` / `withdraw` | JSON: `head` und `key` bzw. `run` | nichts, Rückgabewert |
| `measure` | JSON: `fault`, `file`, `merge`, `run` | `{"run": …, "result": "fixed"}` oder `"pending"` |

## Fehlerzettel

Eine JSON-Datei im Eingangsordner, geschrieben vom Betreiber (Besitzer und Rechte werden geprüft): `schema` (`TIM_FAULT_V1`), `fault` (Nummer),
`file` (muss in `merge_scope.modify_files` stehen), `description` (nur für den Erbauer, erscheint nie bei GitHub), `expected_error`
(Name des Fehlers, mit dem der neue Test auf dem alten Stand scheitert). Höchstens zwei Versuche je Zettel.

## Ablauf

`reserved → built → reviewed → publishing → published → merged → measured`, sonst `discarded` (nur vor der Veröffentlichung oder nachweislich nie
gepusht) oder `finishing → ended-unmerged`.

1. **Reservieren:** Schalter an, kein offener Vorgang, kein ungeklärter Merge, kein Versuch in den letzten 24 Stunden (GitHubs Uhr). Die
   Einschaltkennung gilt ab hier und wird nie ausgetauscht.
2. **Bauen und belegen:** Der Veröffentlicher macht aus der Antwort selbst genau einen Commit. Der neue Test muss auf dem alten Stand aus dem
   erwarteten Grund scheitern und einen gesunden Fall enthalten. Die ganze Suite läuft vorher und nachher; alle bisherigen Tests müssen mit demselben Ergebnis laufen.
3. **Prüfen:** Der Prüfer baut Basis, Commit und Regeln aus seinem eigenen Klon nach. Sein Urteil gilt nur für genau diesen Stand und diese Einschaltung.
4. **Veröffentlichen:** Push (legt nur an, verschiebt nie), PR, Status. Jeder Schritt liest vorher den Schalter. Wird etwas unterbrochen, geht es nie weiter, sondern in den Abschluss.
5. **Abschluss ohne Merge:** Urteil zurückziehen, auf angekündigte Merge-Läufe warten, PR schließen, zweimal im Abstand von 10 Minuten dasselbe lesen. Gemergt hat immer Vorrang. Das läuft auch bei ausgeschaltetem Schalter.
6. **Nach dem Merge:** Erst wenn die Nachmessung „behoben“ meldet, ist der Vorgang zu Ende und der nächste Fehler darf beginnen.
7. **Später Merge:** Vor jedem neuen Bau werden alle Merges seit dem letzten Abgleich mit dem ganzen Archiv verglichen.

Nicht Lesbares ändert keinen Zustand und sperrt neue Arbeit. Ein Zeitablauf allein gibt nie etwas frei.

## Was das nicht beweist

- Der Tester führt Code des Erbauers aus. Ein bösartiger Test könnte seinen Bericht fälschen; dagegen stehen der abgeschottete Benutzer, die CI und der Prüfer.
- Der Prüfer ist ein Modell. Eine zufällige Marke verhindert, dass Text in der Änderung das Urteil vorgibt, nicht aber jeden Irrtum.
- Bewegt sich `platform-main` nach der Veröffentlichung, endet der Versuch und zählt für den Tag.
- Einrichtung am Mac, Zugänge und das Verhalten des echten GitHub sind noch nicht erprobt.
