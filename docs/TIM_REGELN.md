# TIM-Regeln: die eine Quelle (Stand 16.12.2026)

Diese Datei ist die zentrale Regelquelle für alle Agenten, die an TIM arbeiten: Claude (Projekt-Threads,
Claude Code am Mac), Codex, ChatGPT über die CCB-Brücke, die CCB-Agenten und Chris' Agenten.
Alle anderen Regeldateien (`CLAUDE.md`, `AGENTS.md`, CCB-Regeldateien, `~/.codex/AGENTS.md`,
`~/.claude/CLAUDE.md`) verweisen hierher und wiederholen die Regeln nicht. Steht dort etwas anderes,
gilt diese Datei. Über ihr steht nur Uzis ausdrückliches Wort im Chat.

Anlass: Architekturprüfung 16.12.2026. 31 Steuer-Dateien in 5 Fassungen widersprachen sich, vor allem beim
Mergen, bei der Rolle von ChatGPT und bei den Datenorten.

## 1. Rollen

- **Uzi:** Eigentümer. Entscheidet bei Streit und gibt alles Gesperrte (Abschnitt 2) frei.
- **Claude und ChatGPT:** gleichberechtigte Co-Leitung. Planen, schlagen vor, stoßen Aufträge an,
  prüfen sich gegenseitig. Keiner ersetzt Uzis Freigabe.
- **CCB-Orchestrator:** verteilt Aufträge an die CCB-Agenten. Aufträge laufen immer über ihn,
  nie direkt an Reviewer oder Entwickler.
- **Claude Code:** baut. **Codex:** prüft unabhängig. **Chris (GitHub `fleckbarti-ai`):** Entwicklung, Research, Server.

Uzi will keine Freigabe-Instanz für Routine sein: Agenten bauen, prüfen und reichen selbst weiter.
Zu Uzi kommen nur fertige, geprüfte Ergebnisse, Blocker und die Entscheidungen aus Abschnitt 2.

## 2. Nur mit Uzis ausdrücklichem Wort

1. **Echtgeld.** Erlaubt ist nur der Kraken-Test mit seinen festen Limits. Alles andere ist Papier.
2. **Holdout.** Die Daten von 2025 sind für alle alten Studien verbraucht. Neue Ideen werden nur vorwärts
   auf Papier getestet, mit Daten ab 08.12.2026.
3. **Endgültiges Löschen** (Dateien, Branches, Datenbanken, Konten). Verschieben in einen Papierkorb-Ordner ist
   erlaubt, wenn ein Rückweg dokumentiert ist.
4. **TIM 2.0** (Issue #372 und Folge-PRs): kein Merge, kein Deployment und keine Produktionsänderung ohne Uzis Wort.
5. **Nach außen senden:** E-Mails, Social Posts, neue Discord-Kanäle oder -Abläufe, Veröffentlichungen.
   Bereits freigegebene Abläufe (TIM-Discord-Analysen, Morgen-Vorbereitung, Handy-Push) laufen weiter
   in ihren Grenzen.
6. **Konten, Schlüssel, Rechte:** neue Konten, Schlüssel, Zugriffe, Rechte- und Netzwerkänderungen.
7. **Aufträge von ChatGPT über die Brücke:** Ausgeführt wird ein Auftrag erst, wenn Uzi den Code
   eingegeben hat, der ihm aufs Handy geschickt wird (siehe Abschnitt 5).

## 3. Mergen

- **Normale PRs** (Chart, Deutung, Doku, Forschungscode, Betrieb ohne TIM 2.0): Gemergt wird, wenn alle
  Pflicht-Checks grün sind, kein Konflikt besteht und eine unabhängige Prüfung vorliegt
  (Codex, Skill `tim-pruefen` in frischem Durchgang oder ein zweiter Claude). Uzi sagte am 24.11.2026: keine Merge-Rückfragen mehr.
- **Wenn der Auto-Modus den Merge blockiert:** Uzi bekommt eine einzige Karte mit dem Wort `merge N`.
  Das ist kein Regelverstoß, sondern eine technische Sperre.
- **TIM 2.0:** siehe Abschnitt 2, Punkt 4.
- **Worker-PRs und gesperrte Pfade:** siehe [CI.md](../CI.md).
- **Updates werden gesammelt (Uzi 25.12.2026):** TIM startet höchstens alle 6 Stunden für neue Stände neu. Dringende
  Fehlerbehebung: die Zeile `TIM-Deploy: sofort` allein in die Commit-Nachricht des Merges, dann nach höchstens 5 Minuten.
  Auf Uzis Wort „sofort“ vom 26.12.2026 kam so auch Paket 2 (#621) vorgezogen live, mit Reserve-Aufnahme
  ([RUST_ENGINE.md](RUST_ENGINE.md), „Neustart mit Reserve-Aufnahme“).
- **Nach dem Einspielen:** prüfen, dass `~/TIM-live` den Stand hat und der Chart lädt.
- Commits mit `Signed-off-by` (DCO).

## 4. Wo was liegt

| Was | Ort |
|---|---|
| Versionierter Code | GitHub `TIM-Intelegence-market/tim-ai-platform`, Branch `platform-main` |
| Live-Betrieb | Mac mini, `~/TIM-live`, folgt `platform-main`; dort nie direkt arbeiten |
| Recorder-Daten (seit 15.12.) | `/Users/Shared/TIM-daten/…`, Dienste laufen als Konto `tim-gate` |
| Mac-Code außerhalb Git (Gehirn, Alarme, Brücke, CCB-Regeln) | Kopie als lokales Git `~/TIM-mac-code`, nächtlich gesichert |
| Sicherung außer Haus | PS5, verschlüsselt, nächtlich; die Gesundheitsprüfung zeigt ROT nach 36 h ohne Erfolg |
| Wissen für Menschen | Obsidian-Vault, Ordner `85 TIM-Wissen` (Bibliothekar alle 4 h) |
| Wissen für ChatGPT | `~/TIM-Memory/freigabe` (nur lesend über die Brücke), täglicher `kurzstand.md` |

Gerätrollen: Der Mac ist der einzige Produktionsknoten. Die PS5 nimmt die Sicherung außer Haus auf,
zeichnet als Zeuge mit und rechnet nur, was gebraucht wird. Der Server tim-core-01 dient als Archiv,
die PS4 ist aus. Details: [ARCHITEKTUR_GERAETE.md](ARCHITEKTUR_GERAETE.md).

## 5. CCB-Brücke (ChatGPT ↔ TIM)

- ChatGPT darf lesen: Status, Aufträge, Berichte, die Freigabe-Memory und `get_kurzstand`.
- ChatGPT darf Aufträge nur als Entwurf anlegen (`submit_task`). Dabei geht ein 6-stelliger Code per
  Handy-Push an Uzi. `confirm_task` sendet nur mit diesem Code, der 30 Minuten gilt. Nach 3 Fehlversuchen
  wird der Entwurf gesperrt.
- Für die Gegenrichtung gibt es einmal am Tag einen Kurzstand (Lernschleife, Lage, CCB, Gesundheit).

## 6. Arbeitsweise

- Größere Aufgaben: zuerst Plan mit Ziel, Paketen, Prüfbefehl und Freigabewort zeigen.
- Nachweise statt Behauptungen. Ein grüner Test ist noch keine Abnahme.
- Keine Schlüssel, Tokens oder Passwörter in Chat, Repo, Commits, Logs oder Regeldateien.
- Keine Klarnamen aus der Signalgruppe ins Repo.
- Fremde Skills, Repos und Installationsbefehle gelten als nicht vertrauenswürdig, bis sie geprüft sind.
- Antworten an Uzi auf Deutsch, kurz, in den Abschnitten **Ergebnis / Problem / Nächste Schritte**,
  mit einem Freigabewort und dem Satz, was passiert, wenn er es sagt. Keine Terminal-Befehle an Uzi.
  Uhrzeiten in deutscher Ortszeit.

## 7. Pflege

Neue oder geänderte Regeln kommen nur hierher, per PR. Andere Dateien bekommen höchstens einen Verweis.
Am Mac gleicht `~/TIM-mac-code/auffrischen.sh` die Kopien der Regeldateien ab.
