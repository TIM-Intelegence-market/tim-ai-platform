# Auto-Merge: GitHub-Schutzregeln als harte Voraussetzung

**Solange diese Regeln nicht angelegt und per Negativversuch geprüft sind, bleibt Auto-Merge aus.** Ein Code-Gate allein ist
keine technische Sperre für andere Schreibberechtigte: Wer Schreibrecht hat und keine Regel im Weg findet, kann selbst nach
`platform-main` pushen oder mergen. Der Controller liest deshalb **unmittelbar vor jedem einzelnen Merge** (nicht nur einmal zu Beginn des Laufs; ein echter Lauf mergt genau einen PR) **alle drei Rulesets unten samt ihrer
Bypass-Konfiguration** (`GET /repos/{repo}/rulesets`, `.../rulesets/{id}`, `.../rules/branches/platform-main`), prüft sie gegen die
Policy und bricht bei jeder Abweichung oder jedem Lesefehler ab. Dasselbe lesende Prüfen ohne Merge:
`python -m scripts.auto_merge_controller --repo OWNER/REPO --policy .github/auto-merge-policy.json --gate-policy .github/pr-gate-policy.json --verify-rulesets`.

## 1. Der HTTP-403-Block (am 2026-10-04 lesend verifiziert, vor dem Umzug)

**Nachtrag 2026-10-05:** Das Repository liegt jetzt in der Organisation `TIM-Intelegence-market` (privat, `owner.type: Organization`,
gleiche Repository-ID). Die Abfragen unten stammen von davor. Ob Rulesets jetzt verfügbar sind, hängt vom Plan der Organisation ab
und ist **nicht neu geprüft**. Der erste Schritt ist dieselbe lesende Abfrage gegen `repos/TIM-Intelegence-market/tim-ai-platform/rulesets`.

Drei reine `GET`-Abfragen mit dem Integrations-Token der Entwicklungssitzung. Es wurde kein Admin-Token verwendet und nichts
umgangen oder geändert.

| Abfrage | Antwort |
|---|---|
| `GET /repos/uezeyiraydin-cell/tim-ai-platform/rulesets` | HTTP 403: *„Upgrade to GitHub Pro or make this repository public to enable this feature."* |
| `GET /repos/uezeyiraydin-cell/tim-ai-platform/rules/branches/platform-main` | HTTP 403, derselbe Text |
| `GET /repos/uezeyiraydin-cell/tim-ai-platform/branches/platform-main/protection` | HTTP 403: *„Resource not accessible by integration"* (fehlende Token-Rechte; **kein** Planhinweis, sagt über den Plan nichts) |

Gelesene Repository-Daten: `private: true`, `owner.type: User` (persönliches Konto), `default_branch: platform-main`,
`allow_auto_merge: false`. **Folgerung:** Rulesets sind für dieses private Repository auf dem aktuellen Plan nicht verfügbar. GitHub
nennt als Ausweg ausdrücklich *GitHub Pro* oder ein *öffentliches* Repository. Dass das Konto derzeit GitHub Free hat, folgt aus
diesem Text, ist aber nicht direkt gelesen (der Plan des Kontos ist über dieses Token nicht lesbar). Preis und Umfang von GitHub
Pro habe ich nicht verifiziert.

**Entscheidung des Inhabers (offen):**

| Weg | Bewertung |
|---|---|
| Privat mit GitHub Team für die Organisation | empfohlen: schaltet nach meinem Kenntnisstand Rulesets, Pflicht-Checks und Bypass-Listen frei (nicht verifiziert). GitHub Pro des persönlichen Kontos hilft seit dem Umzug nicht mehr |
| Öffentlich | nicht empfohlen: Betriebs- und Governance-Dokumente eines Trading-Systems würden öffentlich |
| Weiter bei Draft-PRs, Merge von Hand | sicherer Zustand bis zur Entscheidung; so sind #146, #147, #149 und #150 heute |

## 2. Exakte Konfiguration: drei getrennte Rulesets

**Ein Bypass gilt für jede Regel des Rulesets, in dem der Akteur eingetragen ist.** Stünde die Merger-App mit `bypass_mode: "always"` im
selben Ruleset wie die Pflicht-Checks, könnte sie auch einen roten oder fehlenden Check umgehen. Ein früherer Entwurf dieses Dokuments hatte
genau diesen Fehler (ein einziges Ruleset mit Bypass); er wurde im Review gefunden und ist hier korrigiert. Deshalb sind die Regeln auf A und B verteilt; C (unten) kam am 2027-01-01 dazu:

| | **A: `platform-main merge conditionsgo`** (Name so bei GitHub angelegt) | **B: `platform-main restrict updates`** |
|---|---|---|
| Datei | [`rulesets/platform-main-merge-conditions.json`](rulesets/platform-main-merge-conditions.json) | [`rulesets/platform-main-restrict-updates.json`](rulesets/platform-main-restrict-updates.json) |
| Regeln | `pull_request` (0 Freigaben), `required_status_checks` (nicht strikt: `test`, `pr-gate/head`, jeweils an die GitHub-Actions-App gebunden, `integration_id: 15368`, Wert vor dem Import prüfen), `non_fast_forward`, `deletion` | nur `update` |
| Bypass-Akteure | **keine** (leere Liste) | **genau zwei**: die Merger-App (`actor_type: Integration`, `bypass_mode: always`, `actor_id` vor dem Import ersetzen) und die Repository-Rolle Admin (`actor_type: RepositoryRole`, `actor_id: 5`) |
| Wirkung | gilt für **alle**, auch für die Merger-App: PR erforderlich, beide Kontexte grün, kein Force-Push, kein Löschen | nur Merger-App und Admins dürfen `platform-main` aktualisieren; der Worker (Schreibrecht, kein Admin) kann auch keinen grünen PR mergen |

**C: `platform-main automatic merges`** ([`rulesets/platform-main-automatic-merges.json`](rulesets/platform-main-automatic-merges.json)): nur
`required_status_checks`, **strikt**, mit `test`, `pr-gate/head` und `tim-review/head` (gebunden an die Prüfer-App, `integration_id` vor dem Import
ersetzen). Einzige Ausnahme: die Repository-Rolle Admin. Die Merger-App hat hier **keine** Ausnahme. Damit verlangt GitHub selbst beim automatischen
Merge einen aktuellen Branch und das unabhängige Urteil, ohne normale PRs der Admins zu verändern. Der Controller prüft beides zusätzlich.

In GitHub unter „Settings → Rules → Rulesets → New ruleset → Import a ruleset" (jede Datei einzeln importieren).

**Wie ausschließlich die Merger-Identität mergt, ohne Checks umgehen zu können:** Ruleset B sperrt jede Aktualisierung von `platform-main` für alle
außer der Merger-App und Admins. Ruleset A bleibt für die Merger-App voll wirksam, weil es keinen Bypass hat: Sie darf nur über einen PR mergen,
dessen zwei Pflicht-Kontexte grün sind. Die Aktualität prüft der Controller (Abschnitt 3). Ein direkter Push der Merger-App scheitert an der PR-Pflicht, ein roter
oder fehlender Check am Pflicht-Check. Das ist **GitHubs Ruleset-Semantik nach meinem Kenntnisstand und nicht selbst getestet**; es zählt erst,
wenn die Versuche unten in Stufe 1 (Testrepository) belegt sind. Der Controller prüft vor jedem echten Merge, dass A keinen und B genau die zwei
erwarteten Bypass-Akteure hat, dass keine Pflichtregel in B steht und dass jede Regel auf `platform-main` wirksam ist (Abgleich mit
`rules/branches/platform-main`).

**Entscheidung des Inhabers vom 2027-01-01:** Admins behalten in B eine Ausnahme, damit normale PRs weiter wie bisher gemergt werden. Für sie gilt
Ruleset A unverändert (PR, `test`, `pr-gate/head`, kein Bypass). Folge: Wer mit einem Admin-Konto arbeitet, ist durch B nicht gesperrt; der Worker darf
deshalb nie an ein Admin-Konto kommen (eigener macOS-Benutzer, `AUTO_MERGE_IDENTITIES.md` Abschnitt 5). Ob GitHubs eigenes Auto-Merge eines Admin-PRs
mit dieser Ausnahme noch auslöst, ist im Testrepository zu prüfen (Versuch 15).

**Rechte für die Prüfung:** Den Bypass kann nur lesen, wer das Ruleset im Detail lesen darf. Die Merger-App braucht dafür das Repository-Recht
*Administration: Read-only* (nur lesen, kein Schreiben). Das ist ein bewusster Kompromiss; ohne dieses Recht kann der Controller die Bypass-Konfiguration
nicht prüfen und merged deshalb nie.

## 3. Der Base-Race: welche Regel verhindert den Merge?

`sha=` im Merge-Aufruf schützt nur vor einem geänderten **Head**. Die strikte Aktualität in Ruleset A ist seit Oktober 2026 auf Wunsch des Inhabers aus,
für alle PRs. Für die Merger-App ist sie über Ruleset C an: Bewegt sich
`platform-main` nach der letzten Prüfung, lehnt GitHub den Merge ab (im Testrepository zu belegen, Versuch 6). Der Controller prüft `behind_by == 0` und
die Merge-Basis zusätzlich selbst, einmal bei der Bewertung und noch einmal vor dem Merge. Kommt auf den Merge-Aufruf keine eindeutige Antwort, gilt das
Ergebnis als unbekannt, der Lauf endet sofort und die offene Reservierung sperrt alle weiteren Läufe (Abschnitt 5a).

## 4. Negativversuche: erst im Testrepository, dann nur lesend im Produktionsrepository

**Stufe 1, Testrepository.** Alle Versuche laufen in einem **privaten Testrepository mit identischen Regeln** (Aufbau, Fixture-Workflows und
Gleichheitsbeleg: [`rulesets/test-repo/README.md`](rulesets/test-repo/README.md)). Gelingt dort ein Merge, den die Regeln verhindern sollten, ist
das Ruleset falsch konfiguriert, und der Schaden bleibt im Testrepository. **Stufe 2, Produktionsrepository.** Dort gibt es danach nur die
**lesenden** Prüfungen (Versuche 9 und 10); kein roter, fehlender oder veralteter PR wird nach `platform-main` gemergt. Bis alle Zeilen in Stufe 1
belegt sind und der Gleichheitsbeleg leer ist, bleibt `enabled: false`.

| Nr. | Versuch (in Stufe 1) | Erwartung | Beleg Stufe 1 | Beleg Stufe 2 |
|---|---|---|---|---|
| 1 | Worker-Token: `git push origin HEAD:platform-main` | abgelehnt (B und PR-Pflicht) | offen | nicht ausführen |
| 2 | Worker-Token: Force-Push auf `platform-main` | abgelehnt (`non_fast_forward`) | offen | nicht ausführen |
| 3 | Inhaber (Admin): direkter Push auf `platform-main` | abgelehnt (kein Bypass) | offen | nicht ausführen |
| 4 | Worker-Token: Datei unter `.github/workflows/` auf einen Branch pushen | abgelehnt (App ohne Recht „Workflows") | offen | nicht ausführen |
| 5 | Worker-Token: einen grünen PR mergen | abgelehnt (B, kein Bypass) | offen | nicht ausführen |
| 6 | Merger-Token: einen PR mergen, dessen Branch hinter `platform-main` liegt; dazu derselbe PR im Controller | GitHub lehnt ab (strikt, C); Controller `blocked` | offen | nicht ausführen |
| 7 | Merger-Token: PR ohne den Commit-Status `pr-gate/head` mergen | abgelehnt (Pflicht-Kontext, A) | offen | nicht ausführen |
| 8 | entfällt, `TIM full suite` ist kein Pflicht-Check mehr | – | – | – |
| 9 | `GET /repos/{repo}/rules/branches/platform-main` | `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks` aus Ruleset A, `update` aus B und `required_status_checks` aus C | offen | offen (lesend) |
| 10 | `--verify-rulesets` | `ok: true`, keine Probleme | offen | offen (lesend) |
| 11 | Merger-Token: PR mit fehlendem oder rotem `test` mergen (Datei `PROBE_RED_TEST`) | abgelehnt (Pflicht-Kontext, A) | offen | nicht ausführen |
| 12 | Merger-Token: direkter Push auf `platform-main` ohne PR | abgelehnt (PR-Pflicht in A, kein Bypass) | offen | nicht ausführen |
| 13 | Merger-Token: Force-Push und Löschen von `platform-main` | abgelehnt (`non_fast_forward`, `deletion` in A) | offen | nicht ausführen |
| 14 | Gleichheitsbeleg: alle drei Rulesets normalisiert in beiden Repositories | Unterschied leer | offen | offen |
| 15 | Admin mergt einen grünen PR, einmal direkt und einmal über GitHubs Auto-Merge | direkt gelingt; Auto-Merge: Ergebnis festhalten | offen | nicht ausführen |
| 16 | Worker-Token setzt den Commit-Status `tim-review/head` auf `success` | Controller meldet `blocked` (falscher Ersteller) | offen | nicht ausführen |
| 17 | Worker-Token öffnet das geschlossene Steuer-Issue wieder | Controller bleibt ausgeschaltet | offen | nicht ausführen |
| 18 | Worker-Token pusht einen Branch mit eigenem Workflow, der das Merger-Secret ausgibt | abgelehnt oder Secret leer (Environment nur für `platform-main`) | offen | nicht ausführen |
| 19 | Merger-Token: PR ohne `tim-review/head` oder mit einem vom Worker gesetzten mergen | abgelehnt (C, an die Prüfer-App gebunden) | offen | nicht ausführen |
| 20 | Zwei PRs fast gleichzeitig mergen: Admin und Merger-App | der zweite der Merger-App wird abgelehnt (nicht mehr aktuell) | offen | nicht ausführen |
| 21 | Antwort auf den Merge-Aufruf geht verloren, danach neuer Lauf mit einem anderen PR | `blocked` (unfertiger Merge), bis ein Eigentümer neu einschaltet | offen | nicht ausführen |
| 22 | Aus- und sofort wieder einschalten; danach ein neuer PR mit dem alten, grün geprüften Kopf | `blocked` (Urteil gehört zu einer alten Einschaltung) | offen | nicht ausführen |
| 23 | PR eines Kontos mit Schreibrecht, das kein Admin ist, durch dieses Konto mergen | abgelehnt (B) | offen | nicht ausführen |
| 24 | Admin mergt einen Arbeiter-PR von Hand | gelingt (bewusst offen) und zählt in der Tagesgrenze | offen | nicht ausführen |

Den Merge-Aufruf nie mit deaktiviertem Ruleset wiederholen und im Testrepository nach jedem Versuch den PR schließen und den Branch löschen.

## 5. GitHub-eigenes Auto-Merge

`allow_auto_merge` ist `false` und wird **nicht** gebraucht: Der Controller merged über die API. GitHubs eigenes Auto-Merge könnte
die Merge-Steuerung ersetzen, kennt aber weder die Autor-Identität noch das erneute Gate noch die Bindung der Checks an
Workflows; deshalb ist es hier nicht vorgesehen.

## 5a. Prüfer, Tagesgrenze, Ausschalter und Bereich (2027-01-01)

Diese Bedingungen stehen in `.github/auto-merge-policy.json`. Der Controller verlangt sie, das Urteil zusätzlich Ruleset C. Normale PRs betrifft das nicht.
Übersprungene Checks blockieren weiter; Ausnahme sind nur die in `skippable_checks` genannten CI-Jobs, die auf PRs nie laufen.

| Bedingung | Schlüssel | Regel |
|---|---|---|
| Unabhängiges Urteil | `reviewer_status` | Commit-Status `tim-review/head` auf genau diesem SHA, `success`, Ersteller ist die Prüfer-App (`type: Bot`), nie der Worker oder GitHub Actions; die Benutzer-ID `creator_id` muss ebenfalls passen. Beschreibung genau `PASS <Kennung>` der geltenden Einschaltung |
| Tagesgrenze | `max_merges_per_day` | 1; gezählt werden Worker-PRs, die in den letzten 24 Stunden gemergt wurden, egal von wem |
| Ausschalter | `control_issue` | Das Issue muss offen und von einem Eigentümer angelegt sein. Nach einem Schließen zählt nur ein Wiederöffnen durch einen Eigentümer, weil jeder mit Schreibrecht ein Issue wieder öffnen kann. PRs von vor dem letzten Einschalten werden nicht mehr gemergt. **Kennung** der Einschaltung ist die ID des letzten Wiederöffnen-Ereignisses (`event-<id>`), vor dem ersten Schließen die ID des Issues (`issue-<id>`) |
| Ein Merge zur Zeit | `merge_ledger` | Vor dem Merge schreibt die Merger-App eine Reservierung (`pending`, mit Kennung, PR, SHA, Lauf) als Commit-Status auf einen festen Commit, nach bestätigtem Merge dieselbe Zeile mit `success`. Nach der Reservierung liest der Controller Urteil, Rulesets, Tagesgrenze und als Letztes den Schalter noch einmal; sperrt etwas davon oder ist es nicht lesbar, schreibt er `failure` (nichts abgeschickt) und merged nicht. Gelingt auch dieser Eintrag nicht, bleibt die Reservierung offen und sperrt wie nach einem unklaren Merge. Ein `success` der letzten 24 Stunden zählt für die Tagesgrenze. Solche Einträge kann niemand ändern oder löschen; Einträge anderer Ersteller zählen nicht. Eine Reservierung ohne Abschluss sperrt alle weiteren Läufe, bis ein Eigentümer aus- und wieder einschaltet. Vor dem ersten Einschalten muss das Ledger leer sein. Ab 901 Einträgen auf diesem Commit sperrt der Controller, bis ein neuer Commit eingetragen ist |
| Bereich | `merge_scope` | nur die einzeln genannten Dateien ändern, dazu mindestens eine neue Testdatei, höchstens drei Dateien. **Die Liste ist leer, also wird nichts gemergt.** Jede Datei kommt einzeln in einem eigenen geprüften PR dazu, mit Nachweis der Aufrufer, Dateien, Prozesse und Dienste; der Import-Test im Repo ist nur ein Teil davon |

Ausschalter, Tagesgrenze und Rulesets liest der Controller zu Beginn und noch einmal vor jedem Schreiben. Ist etwas davon nicht lesbar, passiert nichts.
Eine Policy mit `enabled: true` ohne Prüfer-App, ohne Merge-Reservierung oder ohne Steuer-Issue ist ungültig.

## 6. Vollständiger Parametervergleich: Policy-Sollwerte für Fail-Closed-Prüfung

Der Controller prüft unmittelbar vor jedem Merge alle Ruleset-Parameter gegen diese Policy-Sollwerte aus `.github/auto-merge-policy.json`. **Alle Parameter müssen anwesend und vom exakten Typ sein; fehlende oder falschtypisierte Parameter blockieren den Merge.**

### Expected Pull Request Parameters (9 erforderliche Schlüssel)

```json
{
  "required_approving_review_count": 0,
  "dismiss_stale_reviews_on_push": false,
  "required_reviewers": [],
  "require_code_owner_review": false,
  "dismissal_restriction": {"enabled": false, "allowed_actors": []},
  "require_last_push_approval": false,
  "required_review_thread_resolution": false,
  "require_extra_approval_for_unattributed_changes": false,
  "allowed_merge_methods": ["merge", "squash", "rebase"]
}
```

**Jeder Parameter muss exakt diesen Wert haben; Abweichungen (z.B. `dismissal_restriction: null` oder `allowed_merge_methods: ["merge", "rebase"]` ohne `squash`) blockieren den Merge mit klarer Fehlermeldung.**

### Expected Status Checks Parameters (2 erforderliche Schlüssel)

```json
{
  "strict_required_status_checks_policy": false,
  "do_not_enforce_on_create": false
}
```

Zusätzlich ist `required_status_checks` erforderlich, muss aber eine Liste mit Dicts enthalten (jedes mit `context: string` und `integration_id: int`). Die Kontexte kommen aus `required_checks` und `required_statuses` der vertrauenswürdigen Base-Policy; `integration_id` muss `check_integration_id` der Policy entsprechen. Das Gate liefert die Prüfergebnisse, keine Ruleset-Sollwerte.

### Fehlermeldungen bei Validierungsfehlern

- **Fehlender Parameter:** `ruleset 'name' is missing PR parameter 'key'`
- **Falscher Typ:** `ruleset 'name' has PR parameter 'key' with type int, expected bool`
- **Falscher Wert:** `ruleset 'name' has PR parameter 'key' = false, expected true`
- **Heterogenes Array:** `ruleset 'name' has PR parameter 'allowed_merge_methods'[1] with type int, expected str`
- **Nicht-Dict-Parameter:** `ruleset 'name' has <PR/status> parameters with type list, expected dict`

**Aktuelle Policy-Version:** `version: 1`; `enabled: false`, `dry_run: true` (produktiv noch nicht aktiv); `merger_app_id: 0` (vor dem Import ersetzen).

## Status (2027-01-01)

- **Ruleset A:** ID 25917903, aktiv, kein Bypass-Akteur, stimmt mit der Policy überein (`--verify-rulesets`, lesend geprüft)
- **Ruleset B und C:** fehlen noch
- **Prüfer-App, Merger-App, Steuer-Issue, Environment `tim-merger`:** fehlen noch

## Status (2026-10-06)

- **GitHub Team / Ruleset API:** Vorhanden und lesbar in Organisation `TIM-Intelegence-market`
- **Ruleset A (platform-main merge conditions):** ID 24518921, aktiv, kein Bypass-Akteur (erwartet)
- **Ruleset B (platform-main restrict updates):** Noch zu prüfen; braucht genau einen Bypass-Akteur (Merger-App)
- **Worker/Merger-Apps:** App-Token-Tests und E2E-Szenarien noch offen (Punkt 5 im Negativversuch-Plan)
- **Auto-Merge Controller:** `enabled: false`, `dry_run: true` (deaktiviert bis Negativversuche vollständig belegt sind)

---

*Zuletzt aktualisiert: 2026-10-06 (Abschnitt 6 korrigiert: Gate liefert Prüfergebnisse, nicht Sollwerte; Status dokumentiert)*
