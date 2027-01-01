# S64: Trade-Reflexion tim_plan_journal_short: AGAINST_TREND (Präregistrierung, Entwurf)

| Feld | Wert |
|---|---|
| Studie | S64 |
| Version | **Entwurf 0.1 – wartet auf Uzis Freigabe (Forschungsbereich Stufe 2); vorher werden keine Daten geladen** |
| Erzeugt | 2027-01-01 03:30 Ortszeit vom Studien-Generator (`src/research_lab/workshop/generator.py`) |
| Idee | I-0005 aus Quelle „Reflexion jedes Papier-Trades“ (`data/research/IDEEN.jsonl` auf dem Mac) |
| Vorlage | Regel-Backtest auf dem Archiv (wie S4–S7, S9, S10) |
| Spezifikation | SHA-256 `6ffe227e9c79a06155b5774c39ccb463a3c1fae8d30fa38385221da03d1d6dce` |
| Protokoll | `../PROTOKOLL.md` Version 1.3 |
| Holdout | ab 2025-01-01, wird nur mit Uzis ausdrücklichem Wort geladen |
| Register | Außerhalb des Registers (prospektive Papier-Journal-Daten, Uzis Entscheidung 11.11.2026, PR #214); belegt keine Registerplätze. |

## 1. Fragestellung

Zeigt sich in den Papier-Trades des TIM-Plan-Journals ein Muster, bei dem Trades gegen den Marktzustand durchgeführt werden, und kann eine Regeländerung diese Trades auf neuen Daten verbessern?

## 2. Hypothese und Herkunft

In tim_plan_journal_short zeigt sich bei 6 von 20 Trades: Trade gegen TIMs Marktzustand. Eine Regeländerung dagegen verbessert das Netto-Ergebnis auf neuen Daten.

Gegenargument: Muster aus wenigen, überlappenden Papier-Trades; die Abhilfe muss auf Archiv und frischen Daten bestehen.

## 3. Vorbelastung

Keine bekannte Vorbelastung angegeben; Ideen-Prüfung fand keine ähnliche Studie.

## 4. Daten

- archive_spot_klines (Binance Spot-Kerzen (Archiv))
- plan_journal (Papier-Plan-Journal)

## 5. Varianten und Regeln

| Variante | Regel | Parameter (fest) |
|---|---|---|
| V1 | Abgeleitet: Basis: Ausstieg wie bisher beim Schlusskurs jenseits der Ungültigkeitsmarke. | `{"bestaetigung_kerzen": 1, "puffer_prozent": 0.0}` |
| V2 | Abgeleitet: Ausstieg erst, wenn zwei Schlusskurse in Folge 0,2 Prozent jenseits der Marke liegen. | `{"bestaetigung_kerzen": 2, "puffer_prozent": 0.2}` |

Kosten: Die Studie verwendet keine zusätzlichen Kosten, da sie auf bestehenden Papierdaten basiert.

Zufallsvergleich: Die Zufallsbaseline ist die durchschnittliche Rendite bei zufälliger Handelsentscheidung unter Berücksichtigung der historischen Kursbewegungen.

## 6. Messgröße und Entscheidung

- Messgröße: Netto-Rendite
- Kleinster Effekt: 0,1 Prozentpunkte Median-Rendite
- Mindestzahl Fälle: 20 (sonst „nicht prüfbar“; Zähllauf vor jeder Auswertung)
- Stoppregel: Feste Fallzahl von 20 Trades erreicht

## 7. Bekannte Grenzen

- Die Studie basiert auf Trades aus dem TIM-Plan-Journal, die nicht in den Archivdaten enthalten sind.
- Es wird nur ein Vergleich zwischen zwei Varianten durchgeführt, da die Fallzahl begrenzt ist.
- Die Regeländerung muss auf frischen Daten getestet werden, um eine Verbesserung des Netto-Ergebnisses zu zeigen.

## 8. Feste Grenzen

- Nur Papier, kein Echtgeld, keine echten Orders.
- Risikogrenzen und Kostenmodell ändern sich nie automatisch.
- Holdout ab 2025-01-01 wird nie geladen; öffnen nur mit Zustimmung von Uzi und Barti, Uzis ausdrückliches Wort bleibt Pflicht.
- Kein automatischer Merge; gemergt wird nur nach Uzis „merge“. Ausnahme ab Stufe 2: ein Studien-Entwurf (eine Datei unter docs/research_lab/studien/) nach Codex-„OK“ und grünen Pflicht-Checks.
- Eine neue Strategie-Version zählt im Papier erst nach bestandenem prospektivem Test und Uzis Karte.

## Änderungsprotokoll

| Datum | Version | Änderung |
|---|---|---|
| 2027-01-01 | 0.1 | Entwurf vom Studien-Generator aus Idee I-0005 |
