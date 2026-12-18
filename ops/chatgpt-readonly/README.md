# ChatGPT-Lesezugang (nur lesen), Freischaltung vorbereitet, NICHT installiert

Ziel: ChatGPT liest TIM selbstständig (Marktdaten, aufgezeichnete Dateien, Code, Forschung, Protokolle), ohne dass Claude pro Abfrage läuft. Alle Werkzeuge sind reines Python ohne Modellaufruf. TRADING_AUTHORIZED=NO bleibt unverändert.

## Trennung
| Zugang | Tunnel | Inhalt | Wer |
|---|---|---|---|
| CCB-Brücke (Aufträge, Berichte, Abbrechen) | `tim-ccb-bridge`, Profil `ccb-bridge.yaml` | `ccb_bridge_mcp.py` | autorisierte Agenten / Uzi, bleibt unverändert |
| Nur-Lese-Zugang | NEUER Tunnel, Profil `~/TIM-readonly/tunnel/profile.yaml` | nur `src.ops_mcp.mcp_server` im Profil `chatgpt_readonly` (28 Werkzeuge, ohne `tool_health`, alle `readOnlyHint`; alle Pfade nur aus der Freigabeliste inkl. `sources`) | ChatGPT |

ChatGPT bekommt für den Lesezugang ein eigenes Plugin auf dem neuen Tunnel. Das alte Plugin "TIM CCB-Bruecke" wird nicht mehr für ChatGPT gebraucht und kann beim Umstellen gelöscht werden (Uzi). Nichts an der CCB-Brücke wird geändert.

## Ordner (alles unter `~/TIM-readonly`, nichts unter `~/CCB-TIM-Bridge`)
`repo/` (Code-Kopie) · `bin/tunnel-client` (eigene Kopie des Programms) · `tunnel/profile.yaml` · `logs/` (Tunnel + Server) · `run/` (pid, health.url) · `secret/runtime_key` (Ordner 700, Datei 600) · `config/approved_roots.json` (Freigabeliste) · `export/ccb_reports/` (kuratierte Berichtskopien) · `run_tim_ops_readonly.sh`.
Lesebereiche stehen NUR in `approved_roots.json` (je Ordner die freigegebenen Dateimuster, wer freigab und wann); ohne gültige Liste startet das Profil nicht. CCB-Berichte liest ChatGPT nur aus `export/ccb_reports` (`export_ccb_reports.sh`, nur `*.md`), nie aus `~/CCB-TIM-Pilot`.

## Was der Server NICHT kann (durch Test belegt)
Keine Befehle ausführen, kein Netzwerk, keine Dateien schreiben (`test_package_cannot_run_commands_or_reach_the_network`, `test_package_has_no_write_paths`); DB nur mit Rolle `tim_ops_ro`, die bei jeder Verbindung geprüft wird (in ALLEN Schemas: keine Schreib-/Anlegerechte auch nicht spaltenweise, keine Sequenzen, keine SECURITY-DEFINER-Funktionen, keine Mitgliedschaften); Dateien nur über Dateideskriptoren (kein Prüfen-dann-Öffnen), mit echten Lesegrenzen; 2025-Holdout wird am Namen UND am Zeitstempel im Inhalt erkannt (unbekannter Zeitstatus = abgelehnt); Geheimnisse, Symlinks und Hardlinks werden nicht ausgeliefert.

## Schritte zur Freischaltung (jeder nur auf Uzis ausdrückliches Wort)
1. **Codex-Abnahme** des Commits und Reviewer-Zettel im PR-Text (Review gate grün).
2. **Merge** des PR (Uzi).
3. **Datenbank-Rolle** anlegen: ein Administrator führt `ops/postgres/tim_ops_ro.sql` aus (`\password` interaktiv), danach den Prüfblock am Ende; alle Abfragen müssen 0 Zeilen/false liefern. DSN im Schlüsselbund ablegen: Dienst `tim-ops-ro-dsn`.
4. **Ordner und Code-Kopie:** `~/TIM-readonly` anlegen (`secret/` mit Rechten 700), abgenommenen Commit nach `~/TIM-readonly/repo` kopieren (nur Lesen; nicht `~/TIM-live`), Tunnel-Programm als eigene Kopie nach `~/TIM-readonly/bin/`.
5. **Freigabeliste und Export:** `approved_roots.json.template` → `~/TIM-readonly/config/approved_roots.json` (Platzhalter ersetzen, nur Bereiche behalten, die Uzi freigibt), `export_ccb_reports.sh` laufen lassen, dann `python -m src.ops_mcp.preflight --manifest ~/TIM-readonly/config/approved_roots.json`. Status PASS oder REVIEW (Liste `secret_like_content` und `time_status_unknown_files` durchsehen); bei FAIL (z. B. 2025-Zeilen in einer Datei) nicht weiter.
6. **Neuer OpenAI-Tunnel + Runtime-Schlüssel** (Uzi): Tunnel anlegen unter https://platform.openai.com/settings/organization/tunnels; Schlüssel unter https://platform.openai.com/settings/organization/api-keys mit den Rechten "Tunnels Read" und "Use". Schlüssel nur über `save-key-readonly.sh` (verdeckter Dialog) ablegen, nie in Chat oder Repo.
7. **Dateien installieren:** `run_tim_ops_readonly.sh`, `tunnel/profile.yaml`, `com.tim.chatgpt-readonly-tunnel.plist` aus den Vorlagen (Platzhalter ersetzen), `tunnel-client doctor` laufen lassen, dann `launchctl bootstrap`.
8. **ChatGPT-Plugin** auf den neuen Tunnel anlegen, `ops_health` und `data_catalog` aufrufen (`tool_health` gibt es in diesem Profil nicht).
9. Der alte Tunnel `tim-ccb-bridge` bleibt für CCB-Aufträge; sein Schlüssel ist seit 17.12. 03:37 ungültig (401 alle 10 s). Er kann separat erneuert oder abgeschaltet werden.

## Nicht enthalten / UNKNOWN
PS5 und tim-core-01 sind nicht angebunden (Zugriff nur über Warpgate). Parquet und zip werden nicht ausgeliefert. Der Pfad der historischen Tagesdateien (nicht in `approved_roots.json.template`; bei Fund als `data`-Eintrag ergänzen) und `__LAB_DIR__` ist vom Betreiber einzutragen.

## Hinweis zu `sources` in der Freigabeliste
Die Pfade für `live_status`, `ki_log`, `task_db` und `lab_dir` in `approved_roots.json.template` sind Platzhalter nach dem bekannten Aufbau von `~/TIM-live` und NICHT geprüft (UNKNOWN): vor der Freigabe am Mac nachsehen und korrigieren. Fehlt ein Eintrag, meldet das jeweilige Werkzeug `not_configured`; es greift nie auf eine Umgebungsvariable zurück.
