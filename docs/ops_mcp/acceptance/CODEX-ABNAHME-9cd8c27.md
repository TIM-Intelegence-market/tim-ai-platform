# Codex-Abnahme PR #555, Commit 9cd8c272257381a6e870386cd724277680e69c84 (job_4a90aa65e268, 18.12.2026 18:27 Ortszeit)
Gesamturteil: FAIL. Offline-Tests 97 passed, 1 skipped (DB-Test NOT_RUN). Codex hat die Claude-Selbstprüfung nicht benutzt (Datei war für ihn nicht lesbar). Kein PR geändert, keine Freischaltung empfohlen.
Volltext am Mac: ~/CCB-TIM-Pilot/.ccb/ccbd/artifacts/text/completion-reply/job_4a90aa65e268-art_2547bd2a1b084ba2.txt

| Befund | Urteil | Kern |
|---|---|---|
| Commit/Basis | PASS (PR-Zuordnung BLOCKED, offline) | SHA und Basis stimmen |
| Tests/Skip | PASS offline, DB-Test NOT_RUN | Skip = test_coverage.py:213-216 |
| DB-Rechte | FAIL | Prüfung nur Schema public; effektive Rechte in allen Schemas nicht belegt |
| Dateisystem/Geheimnisse | FAIL | Race zwischen Prüfung und Öffnen; read() liest nach Ausgabelimit weiter; Geheimnisfilter nur Namen+Muster |
| Holdout | FAIL | data_read prüft keine Zeitstempel im Inhalt; unmarkierte Daten lesbar; preflight nur manuell |
| Wurzel ccb_reports | FAIL | 10.656 Dateien, 54 Symlinks, P21/review-venv; nur kuratierter Exportordner |
| Werkzeuge read-only | FAIL | tool_health startet pgrep und fragt Ollama per HTTP GET ab (widerspricht "kein Netzwerk") |
| Mathematik/CVD | FAIL | Fenster [start,end), Segmentprüfung start<t<=end: Grenzfall setzt das falsche Fenster zurück |
| Frische/Lücken | FAIL | data_catalog kann PASS liefern ohne Abdeckungsprüfung (zu wenige datierbare Dateien, mtime in der Zukunft) |
| Recorder/Laufzeit | BLOCKED | daily_trades/lab_dir Platzhalter, nichts live gegen Datenquellen, PS5/Server nicht gefragt |
| N1 VWAP | PASS (Präzisionsgrenze: DB speichert double) | trade-basiert, numeric-Summen |
| N2 getrennter Zugang | FAIL (Vorlage) | Binary, Profil, Logs, Schlüssel im selben Ordner CCB-TIM-Bridge/tunnel |

Korrekturen vor erneuter Abnahme: fd-basierte Dateizugriffe und echte Lesegrenzen; Holdout mit Default-Deny bei unbekanntem Status; effektive Rechte über alle Schemas; engere Berichtswurzel; tool_health aus dem ChatGPT-Pfad; CVD-Grenzbedingung; Katalog PARTIAL/UNKNOWN bei unbekannter Abdeckung; getrennte Installations- und Geheimnispfade für den Lesetunnel.
