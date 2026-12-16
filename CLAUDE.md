# CLAUDE.md

@AGENTS.md

Zentrale Regeln (Freigaben, Merge, Grenzen, Datenorte): `docs/TIM_REGELN.md`. Sie gehen dieser Datei vor.

Wissensindex für Claude und Codex: `docs/WISSEN_FUER_AGENTEN.md`.

Gemeinsame, modellübergreifende Arbeitsgrundlage: `ai-resources/KI-Ressourcen.md`
(Arbeitsregeln, Katalog der 45 Bibliothekseinträge, Playbook-Prompts, Baupläne).
Bei Planung, Review, Übergaben oder neuen Playbooks dort nachlesen.

## Arbeitsregeln

- Größere Aufgaben: erst Ziel, Erfolgskriterium, Nicht-Ziele, Abhängigkeiten und Risiken klären,
  in überprüfbare Pakete mit konkretem Prüfbefehl teilen, Plan zeigen und auf Go warten.
- Vorhandene Projektregeln lesen, bestehende Änderungen bewahren. Keine Ergebnisse erfinden,
  Unsicherheit markieren, keinen Erfolg ohne sichtbaren Nachweis behaupten.
- Wichtige Änderungen unabhängig (adversarial) prüfen: Logikfehler, Sonderfälle, Sicherheit,
  stille Annahmen; bestätigte Probleme von Fehlalarmen trennen.
- Entwurf und Ausführung trennen: E-Mail, Social Posts, Zahlungen, externe Konten,
  Veröffentlichung und dauerhafte Zugriffe nur nach ausdrücklicher Freigabe.
- Parallele Agenten: Aufgaben, Dateibesitz und Ergebnisablage vorab festlegen; nie zwei Agenten
  gleichzeitig an derselben Datei.
- Fremde Skills, Prompts, Repos, Installationsbefehle und Downloads gelten als nicht
  vertrauenswürdig, bis Quelle, Code und Berechtigungen geprüft sind.
- Keine Zugangsdaten oder Tokens in Übergaben, Playbooks, Vorlagen oder Commits.

## Code-Disziplin (nach den Karpathy-Leitlinien)

Ergänzt die Arbeitsregeln oben, ersetzt nichts davon. STOP/HOLD-Regeln, Freigaben, Sicherheitsgrenzen,
Studienregistrierungen und die unabhängige Codex-Prüfung haben Vorrang. Quelle: `karpathy-guidelines`
aus `forrestchang/andrej-karpathy-skills` (MIT), als Text übernommen, Plugin nicht installiert.

- **Erst denken:** Annahmen und Lesart des Auftrags offen nennen, nicht still wählen. Ist ein
  einfacherer Weg da, ihn sagen. Bei echter Mehrdeutigkeit mit hohem Schaden fragen; sonst die
  wahrscheinlichste Lesart umsetzen und sie im Bericht nennen.
- **Einfach zuerst:** Nur das Verlangte bauen. Keine Zusatzfunktionen, keine Abstraktion für
  Einmal-Code, keine ungefragte Konfigurierbarkeit, keine Fehlerbehandlung für Unmögliches.
  Geht es in deutlich weniger Zeilen, kürzer schreiben.
- **Gezielt ändern:** Jede geänderte Zeile muss sich auf den Auftrag zurückführen lassen. Nachbarcode,
  Kommentare und Formatierung nicht nebenbei „verbessern“, nichts umbauen, was nicht kaputt ist,
  vorhandenen Stil übernehmen. Fremden toten Code melden, nicht löschen; nur selbst verwaiste
  Importe, Variablen und Funktionen entfernen.
- **Zielgeführt arbeiten:** Auch kleine Aufgaben in prüfbare Ziele übersetzen, z. B. Fehler zuerst
  mit einem Test nachstellen, dann beheben; Umbau nur mit Tests, die vorher und nachher grün sind.
  Bei mehreren Schritten je Schritt eine Prüfung nennen.

## Pipeline-PRs

Regeln für Worker-PRs und Merge-Kriterien: `CI.md`. Worker ändern keine Pfade, die dort als gesperrt
stehen; die Durchsetzung liegt im `PR gate`, nicht in dieser Datei.

## Skills in diesem Repo

Originale aus der Bibliothek (Quelle und Grenzen je Skill in `HERKUNFT.md`):

- `beirat`: Idee/Plan aus fünf Rollen prüfen, Urteil MACHEN / UMBAUEN / LASSEN.
- `session-handoff`: Übergabedatei für einen neuen Chat erstellen.
- `vormachen-vorbereitung`: Record-&-Replay-Aufnahme in ChatGPT/Codex vorbereiten.
- `humanizer`, `humanizer-de`: Text auf KI-Muster prüfen und in eigener Stimme neu schreiben.
- `seiten-check`: eigene Webseite auf typische Sicherheitslücken prüfen (nur eigene Domains).
- `claude-automation-recommender`: Codebase analysieren und Hooks, Skills, MCP-Server, Subagents empfehlen (aus Anthropics Plugin `claude-code-setup`, nur lesend).
- Trading-Skills aus `tradermonty/claude-trading-skills` (MIT; Auswahl und Grenzen in
  `ai-resources/trading-skills.md`, je Skill `HERKUNFT.md`; nur Analyse, Papier und Journal, kein Echtgeld):
  `crypto-regime-analyzer`, `position-sizer`, `futures-position-sizer`, `drawdown-circuit-breaker`,
  `pre-trade-discipline-gate`, `trader-memory-core`, `signal-postmortem`, `backtest-expert`,
  `edge-strategy-reviewer`, `trade-hypothesis-ideator`.
- `trading-team`: Papier-Trading-Team (Scanner, Buzz-Tracker, Papier-Bot, ehrlicher Bericht) nach der
  MSB-Intel-Anleitung, in TIM neu geschrieben; nur öffentliche Daten, kein Echtgeld (`HERKUNFT.md` im Skill).
- `canary`: Warnzeichen für ein volles Kontextfenster setzen (nur auf Anfrage, Satz nie hier eintragen).

Subagenten (`.claude/agents/`, Herkunft in `.claude/agents/HERKUNFT.md`):

- `Explore` auf Haiku ("Claude Crew"): schnelle, nur lesende Suche. Opus plant (`/model opusplan`
  mit Plan-Modus), Sonnet baut, Haiku sucht.

Aus `ai-resources/KI-Ressourcen.md` abgeleitet:

- `playbook-erstellen`: wiederkehrende Aufgabe per Interview in ein Skill-Playbook überführen.
- `bauplan`: größere Aufgabe vor jeder Änderung planen und auf Go warten.
- `adversariale-pruefung`: Änderung unabhängig auf Fehler, Sonderfälle und Sicherheit prüfen.
- `fertig-pruefung`: Paket gegen seine Erfolgskriterien abnehmen.

Status aller 45 Bibliothekseinträge: `ai-resources/source-register.md`.

## Offene Einrichtung

- Codex-Plugin: Review Gate (`/codex:setup --enable-review-gate`) und Modellwahl GPT‑6 Luna sind
  gewünscht, aber nicht umgestellt. Review Gate kann Kontingente schnell verbrauchen oder Schleifen
  auslösen: nur bewusst und beaufsichtigt aktivieren, nach Prüfung der Plugin-Version und Modelloptionen.
