# ChatGPT-Lesezugang (nur lesen), Freischaltung vorbereitet, NICHT installiert

Ziel: ChatGPT liest TIM selbstständig (Marktdaten, aufgezeichnete Dateien, Code, Forschung, Protokolle), ohne dass Claude pro Abfrage läuft. Alle Werkzeuge sind reines Python ohne Modellaufruf. TRADING_AUTHORIZED=NO bleibt unverändert.

## Trennung
| Zugang | Tunnel | Inhalt | Wer |
|---|---|---|---|
| CCB-Brücke (Aufträge, Berichte, Abbrechen) | `tim-ccb-bridge`, Profil `ccb-bridge.yaml` | `ccb_bridge_mcp.py` | autorisierte Agenten / Uzi, bleibt unverändert |
| Nur-Lese-Zugang | NEUER Tunnel, Profil `chatgpt-readonly.yaml` | nur `src.ops_mcp.mcp_server` (29 Werkzeuge, alle `readOnlyHint`) | ChatGPT |

ChatGPT bekommt für den Lesezugang ein eigenes Plugin auf dem neuen Tunnel. Das alte Plugin "TIM CCB-Bruecke" wird nicht mehr für ChatGPT gebraucht und kann beim Umstellen gelöscht werden (Uzi). Nichts an der CCB-Brücke wird geändert.

## Was der Server NICHT kann (durch Test belegt)
Keine Befehle ausführen, kein Netzwerk, keine Dateien schreiben (`test_package_cannot_run_commands_or_reach_the_network`, `test_package_has_no_write_paths`); DB nur mit Rolle `tim_ops_ro`, die bei jeder Verbindung geprüft wird (keine Schreib-/Anlegerechte, keine Sequenzen, keine SECURITY-DEFINER-Funktionen, keine Mitgliedschaften); 2025-Holdout, Geheimnisse, Symlinks und Hardlinks werden nicht ausgeliefert.

## Schritte zur Freischaltung (jeder nur auf Uzis ausdrückliches Wort)
1. **Codex-Abnahme** des Commits und Reviewer-Zettel im PR-Text (Review gate grün).
2. **Merge** des PR (Uzi).
3. **Datenbank-Rolle** anlegen: ein Administrator führt `ops/postgres/tim_ops_ro.sql` aus (`\password` interaktiv), danach den Prüfblock am Ende; alle Abfragen müssen 0 Zeilen/false liefern. DSN im Schlüsselbund ablegen: Dienst `tim-ops-ro-dsn`.
4. **Code-Kopie** des abgenommenen Commits nach `~/TIM-readonly/repo` (nur Lesen; nicht `~/TIM-live`).
5. **Vorab-Prüfung der Ordner:** `python -m src.ops_mcp.preflight --read-roots "..." --data-roots "..."` (Werte wie in `run_tim_ops_readonly.sh.template`). Status PASS oder REVIEW (Liste `secret_like_content` durchsehen, Treffer werden bei der Ausgabe geschwärzt) und Ordner mit unbenannten Holdout-Daten prüfen; bei FAIL nicht weiter.
6. **Neuer OpenAI-Tunnel + Runtime-Schlüssel** (Uzi): Tunnel anlegen unter https://platform.openai.com/settings/organization/tunnels; Schlüssel unter https://platform.openai.com/settings/organization/api-keys mit den Rechten "Tunnels Read" und "Use". Schlüssel nur über `save-key-readonly.sh` (verdeckter Dialog) ablegen, nie in Chat oder Repo.
7. **Dateien installieren:** `run_tim_ops_readonly.sh`, `chatgpt-readonly.yaml`, `com.tim.chatgpt-readonly-tunnel.plist` aus den Vorlagen (Platzhalter ersetzen), `tunnel-client doctor` laufen lassen, dann `launchctl bootstrap`.
8. **ChatGPT-Plugin** auf den neuen Tunnel anlegen, `tool_health` und `data_catalog` aufrufen.
9. Der alte Tunnel `tim-ccb-bridge` bleibt für CCB-Aufträge; sein Schlüssel ist seit 17.12. 03:37 ungültig (401 alle 10 s). Er kann separat erneuert oder abgeschaltet werden.

## Nicht enthalten / UNKNOWN
PS5 und tim-core-01 sind nicht angebunden (Zugriff nur über Warpgate). Parquet und zip werden nicht ausgeliefert. Der Pfad der historischen Tagesdateien (`__DAILY_TRADES_DIR__`, `__LAB_DIR__`) ist vom Betreiber einzutragen.
