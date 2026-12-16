# Wegweiser: Grundsatz-Dateien im Repo-Wurzelordner

Stand 16.12.2026. Im Wurzelordner liegen 30 Dateien `TIM_*.md`. Diese Seite sagt, was jede ist und ob sie heute noch gilt.

**Vorrang:** Bei Freigaben, Merge, Grenzen und Datenorten gilt immer [TIM_REGELN.md](TIM_REGELN.md).
Steht etwas in einer Datei unten anders, geht `TIM_REGELN.md` vor.

**Warum sie im Wurzelordner bleiben:** 23 der 30 Dateien werden von Code, Prüfskripten, CODEOWNERS
oder den eingefrorenen TIM-2.0-Belegen (`artifacts/v2_readiness`, `scripts/v2_*`) über ihren Pfad
angesprochen. Wer sie verschiebt, bricht Belege und Hash-Listen von TIM 2.0. Deshalb bleiben sie
liegen; diese Übersicht ordnet sie.

## 1. Verfassung (Grundsätze, gültig, nachrangig zu TIM_REGELN.md)

| Band | Datei | Inhalt |
|---|---|---|
| 1 | [TIM_CONSTITUTION.md](../TIM_CONSTITUTION.md) | Grundverfassung |
| 2 | [TIM_ENGINEERING_GOVERNANCE.md](../TIM_ENGINEERING_GOVERNANCE.md) | Entwicklungsregeln |
| 3 | [TIM_SYSTEM_ARCHITECTURE.md](../TIM_SYSTEM_ARCHITECTURE.md) | Systemaufbau |
| 4 | [TIM_CANONICAL_DATA_MODEL.md](../TIM_CANONICAL_DATA_MODEL.md) | Datenmodell |
| 5 | [TIM_AI_AGENT_CONSTITUTION.md](../TIM_AI_AGENT_CONSTITUTION.md) | KI und Agenten |
| 6 | [TIM_SECURITY_ZERO_TRUST_CONSTITUTION.md](../TIM_SECURITY_ZERO_TRUST_CONSTITUTION.md) | Sicherheit |
| 7 | [TIM_DEVELOPMENT_LIFECYCLE_QUALITY_GATES.md](../TIM_DEVELOPMENT_LIFECYCLE_QUALITY_GATES.md) | Prüfstufen |
| 8 | [TIM_SCIENTIFIC_RESEARCH_EVALUATION_CONSTITUTION.md](../TIM_SCIENTIFIC_RESEARCH_EVALUATION_CONSTITUTION.md) | Forschung und Studien |
| 9 | [TIM_PRODUCTION_OPERATIONS_CONSTITUTION.md](../TIM_PRODUCTION_OPERATIONS_CONSTITUTION.md) | Betrieb |
| 10 | [TIM_LONG_TERM_EVOLUTION_VISION_CONSTITUTION.md](../TIM_LONG_TERM_EVOLUTION_VISION_CONSTITUTION.md) | Langfristziel |

## 2. Fehlerberichte P0-001 bis P0-003 (historisch, abgeschlossen)

Untersuchungen zu Datenlücken, Hash-Fehlern und Verbindungsabbrüchen. Nur als Beleg lesen, nicht als Regel.

- P0-001 Datenabdeckung: [Lückenliste](../TIM_COVERAGE_GAP_REGISTER.md), [Ursachen](../TIM_COVERAGE_ROOT_CAUSE_ANALYSIS.md), [Behebungsplan](../TIM_COVERAGE_REMEDIATION_PLAN.md), [Prüfung](../TIM_COVERAGE_VALIDATION.md)
- P0-002 Datenquellen: [Quellen-Forensik](../TIM_DATA_SOURCE_FORENSICS.md), [Lücken-Einstufung](../TIM_GAP_CLASSIFICATION_REGISTER.md), [fehlende Eingaben](../TIM_MISSING_INPUT_FORENSICS_REPORT.md), [Prüfung](../TIM_P0_002_VALIDATION.md)
- P0-003 Verbindung: [WebSocket-Abbrüche](../TIM_WEBSOCKET_FAILURE_ANALYSIS.md), [Übertragungs-Bericht](../TIM_TRANSPORT_RELIABILITY_REPORT.md), [Prüfung](../TIM_P0_003_VALIDATION.md)
- Hash-Fehler: [OUTPUT_HASH_MISMATCH](../TIM_OUTPUT_HASH_ROOT_CAUSE_REPORT.md)

## 3. TIM 2.0 (Issue #372, eingefroren; Änderungen nur mit Uzis Wort)

- [Hash-Vertrag V2](../TIM_HASH_CONTRACT_SPECIFICATION_V2.md), [Übertragungs-Anforderungen V2](../TIM_TRANSPORT_REQUIREMENTS_V2.md)
- [Blocker-Liste](../TIM_V2_BLOCKER_REGISTER.md), [Behebungsprogramm](../TIM_V2_REMEDIATION_PROGRAM.md), [Bereitschafts-Checkliste](../TIM_V2_READINESS_CHECKLIST.md)
- [Freigabe-Ablauf](../TIM_V2_GOVERNANCE_APPROVAL_WORKFLOW.md), [Zuständigkeiten](../TIM_V2_RACI_MATRIX.md), [Wissenschaftliche Bewertung](../TIM_V2_SCIENTIFIC_READINESS_ASSESSMENT.md)

Die Freigabe-Regeln in den TIM-2.0-Papieren (Rollen, Gremien) sind ein Vorschlag von Oktober.
Wer heute was freigibt, steht in [TIM_REGELN.md](TIM_REGELN.md).

## Pflege

Neue Grundsatz-Texte nicht mehr in den Wurzelordner legen, sondern unter `docs/`, und hier eintragen.
