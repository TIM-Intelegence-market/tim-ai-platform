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
   erwarteten Grund scheitern und einen gesunden Fall enthalten. Er läuft auf altem und neuem Stand gleich und allein;
   genau dieselben Tests müssen danach bestehen. Die ganze Suite läuft auf dem alten Stand, mit der Behebung ohne den neuen Test und mit beidem;
   alle bisherigen Tests müssen mit demselben Ergebnis laufen.
3. **Prüfen:** Der Prüfer baut Basis, Commit und Regeln aus seinem eigenen Klon nach. Sein Urteil gilt nur für genau diesen Stand und diese Einschaltung.
4. **Veröffentlichen:** Push (legt nur an, verschiebt nie), PR, Status. Jeder Schritt liest vorher den Schalter. Wird etwas unterbrochen, geht es nie weiter, sondern in den Abschluss.
5. **Abschluss ohne Merge:** Urteil zurückziehen, auf angekündigte Merge-Läufe warten, PR schließen, zweimal im Abstand von 10 Minuten dasselbe lesen. Gemergt hat immer Vorrang. Jede einmal gesehene PR-Nummer wird
   gespeichert und danach direkt gelesen, auch wenn die Suche sie nicht mehr zeigt. Das läuft auch bei ausgeschaltetem Schalter.
6. **Nach dem Merge:** Erst wenn die Nachmessung „behoben“ meldet, ist der Vorgang zu Ende und der nächste Fehler darf beginnen.
7. **Später Merge:** Vor jedem neuen Bau werden alle Merges seit dem letzten Abgleich mit dem ganzen Archiv verglichen, nach Branch und Commit. Passt nur eines
   von beiden oder ist es ein zweiter Merge nach der Nachmessung, sperrt das: Der Betreiber muss klären, was eingespielt wurde.
   Jeder Merge nach `platform-main`, den irgendeine Antwort von GitHub zeigt, steht sofort und dauerhaft in `merges.json`, auch wenn der Aufruf danach
   abbricht oder nur `show` lief. Gehört einer zu einem Versuch im Archiv und ist weder nachgemessen noch angenommen, sperrt er den nächsten Fehler.
   Namen von Branch und Commit kommen dort nur dazu; fehlt einer, wird einmal nachgefragt und sonst gesperrt.

Nicht Lesbares ändert keinen Zustand und sperrt neue Arbeit. Ein Zeitablauf allein gibt nie etwas frei.
Jede Zustandsdatei trägt eine Prüfsumme; auch ein Schaden, der noch gültiges JSON ergibt, gilt als nicht lesbar.
`merges.json` gibt es zweimal (`merges-copy.json`). Ist eine der beiden beschädigt, hält alles an, bis der Betreiber sie mit `replace merges.json` aus der
anderen herstellt; aus der beschädigten wird nie etwas gelesen. Während beide geschrieben werden, steht die neue Liste zuerst in `merges-new.json`; nach
einem Abbruch gilt nur sie. Ist sie beschädigt, sagen beide Verschiedenes oder sind beide beschädigt, bleibt es gesperrt, und nur eine neue Einrichtung hilft.

## Was das nicht beweist

- Der Tester führt Code des Erbauers aus, auch beim Laden der reparierten Datei und in den Testfunktionen. Ein bösartiger Test könnte seinen Bericht fälschen; dagegen stehen der abgeschottete Benutzer, die CI und der Prüfer.
- Der Prüfer ist ein Modell. Eine zufällige Marke verhindert, dass Text in der Änderung das Urteil vorgibt, nicht aber jeden Irrtum.
- Der Prüfer fragt den Schalter nicht selbst ab, weil seine App dafür ein weiteres Leserecht bräuchte. Der Veröffentlicher fragt ihn direkt davor, und
  ein `PASS` gilt an der Einspielstelle nur bei eingeschaltetem Schalter und für genau diese Einschaltung.
- Nach einem Absturz kann ein Kommando bis zu seiner Zeitgrenze weiterlaufen. Seine Antwort liest niemand mehr, und der verworfene Versuch zählt für
  den Tag. Es bekommt die Sperre des Veröffentlichers absichtlich nicht in die Hand.
- Einige Sperren löst nur der Betreiber nach eigener Prüfung: unlesbarer Zustand, fremder Stand auf dem Branch, ein Merge außerhalb des Workflows.
  Dafür gibt es `scripts/self_fix_resolve.py` (nur bei ausgeschaltetem Schalter, Fakten kommen weiter von GitHub).
- Bewegt sich `platform-main` nach der Veröffentlichung, endet der Versuch und zählt für den Tag.
- Die Einrichtung am Mac steht in [`SELF_FIX_MAC.md`](SELF_FIX_MAC.md). Sie, die Zugänge und das Verhalten des echten GitHub sind noch nicht erprobt.
