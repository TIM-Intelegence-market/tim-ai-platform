# S41 Status: NICHT VALIDIERT (bis zur methodischen Revalidierung)

Stand 23.12.2026, Uzis Freigabe "Gamma V2, G-1 bis G-4", Bedingung 2. Fehler-ID **E-01**.

**Die Studie S41 und ihre bisherigen Ergebnisse belegen nichts über die Call Wall.** Kein Ergebnis aus S41 darf als
bestanden, als Beleg oder als Grundlage für ein Signal verwendet werden, auch nicht, wenn die Abfrage später
`BESTANDEN` ausgibt.

## Abweichung

| | Definition der "Call Wall" |
|---|---|
| Präregistrierung 1.0 | Strike mit dem größten Call-**Open-Interest** über dem Kurs, Feld `call_wall` |
| Gemessen (Log und Code) | Strike mit dem größten Call-**Gamma-Exposure** am oder über dem Indexpreis (`call_gamma_wall`) |

Messung am 23.12.2026 auf `~/TIM-live/data/options/gamma_levels.jsonl`, alle Zeilen ab 25.11.: in 1980 von 8271
Zeilen (24 %) ist `call_wall` gleich der größten Call-OI-Wand, in den übrigen nicht. Gezählt wurden alle Log-Zeilen,
nicht die 4-Stunden-Stichprobe der Studie. Die Liste liegt nicht im Repo (Log am Mac).

## Was unverändert bleibt

- `S41_GAMMA_CALLWALL_VORWAERTS_PRAEREGISTRIERUNG.md` und `src/research_lab/forward/gamma_callwall.py` sind
  byteweise unverändert (ein Test prüft die Prüfsummen).
- Das Level-Log behält das Feld `call_wall` mit derselben Bedeutung. Neue Zeilen nennen die Definition mit
  (`schema`, `definitions`).

## Ausgabesperre

Die Sperre sitzt im Paket (`src/research_lab/forward/__init__.py`). Sie greift bei jedem Import und bei jedem Aufruf
über `python -m` oder `runpy` (der Lader des Moduls gibt dort das gesperrte Modul aus).

Seit 24.12.2026 (Uzis Wort „sperre zu“) greift sie auch beim Direktstart: Am Ende der eingefrorenen Datei stehen
wenige Zeilen, die die Sperre des Pakets selbst setzen, wenn die Datei nicht über den Lader des Pakets läuft
(`python src/research_lab/forward/gamma_callwall.py`, `runpy.run_path`, `exec`). Regeln, Schwellen, Rechenweg und
Ergebnisse der Studie sind unverändert; geändert hat sich nur der Prüfwert der Datei (Test E-01). Der registrierte
Befehl in der Präregistrierung bleibt der `-m`-Aufruf.

## Nächster Schritt (nicht freigegeben, Paket G-8)

Neue Version mit neuem Start und getrennten Merkmalen `call_oi_wall` und `call_gamma_wall`. Die alten Stände
zählen dort nicht.
