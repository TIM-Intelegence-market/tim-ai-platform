# Archiv: Claude-Agenten und Trading-Skills

Stand 27.12.2026, auf Uzis Wort „archiv“. Hier liegt, was Claude nicht mehr laden soll. Nichts wurde gelöscht, die
Dateien sind unverändert verschoben. Pfade in ihren Texten zeigen noch auf den alten Ort unter `.claude/`.

## Agenten (`agents/`)

| Archiviert | Ersatz (Skill in Uzis Claude-Konto) |
|---|---|
| `pr-reviewer`, `chart-ui-pruefer`, `control-center-pruefer` | `tim-pruefen` |
| `daten-steward` | `tim-daten` |
| `mac-server-waechter` | `tim-lage` |
| `journal-auswerter` | `tim-bilanz` |
| `quellen-abgleicher` | `tim-gruppe` |

Aktiv geblieben: `studien-pruefer` (der Skill `tim-edge` ruft ihn auf) und `Explore` (sparsame Suche).

## Trading-Skills (`skills/`)

Die zehn Skills aus `ai-resources/trading-skills.md` und `trading-team`. Kein Ablauf im Repo und kein TIM-Skill ruft sie
auf. Der frühere Mac-Dienst `com.tim.trading-team` ist nicht mehr eingerichtet, seine letzten Daten sind vom 11.11.2026.

## Zurückholen

`git mv archiv/claude-werkzeuge/agents/<name>.md .claude/agents/` oder
`git mv archiv/claude-werkzeuge/skills/<name> .claude/skills/`, dann `CLAUDE.md` ergänzen.
