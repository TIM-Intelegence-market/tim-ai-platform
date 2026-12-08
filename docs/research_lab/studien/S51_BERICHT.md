# S51 Bericht: Zonen-Abpraller mit Tagestrend (2020–2022) – VERWORFEN

Vorab-Regeln: `S51_ZONEN_ABPRALLER_TREND_PRAEREGISTRIERUNG.md` (Commit 7d6ef59b, vor jedem Lauf).
Code: `src/research_lab/studies/s51.py` (dc76cfce), gerechnet am 08.12.2026 auf dem Mac, nur lesend.
Validierung 2023–24 **nicht geöffnet** (kein Training bestanden), Holdout 2025 nie geladen.

## Lauf
- Nachgespielte Level-Übersicht alle 5 Min (2020-01-26 bis 2024-12-31): 38 574 Besuche, 31 277 abgelehnt.
- Zählung (ergebnisblind): H1 2020–22 2 734, H2 2 500 → Mindestzahl 50 erfüllt.
- Kandidaten je Tagestrend: mit 16 186, gegen 14 948, unbekannt 143.

## Training 2020–2022 (Protokoll-Kosten, Wochen-Bootstrap, Holm)
| Gruppe | n | netto R/Trade | brutto | Stress | Kosten R | Treffer | Untergrenze | bestanden |
|---|---|---|---|---|---|---|---|---|
| H1 mit Trend, Stop ≥ 0,25 % | 2 734 | −0,337 | −0,054 | −0,619 | 0,283 | 38 % | −0,379 (α 0,05) | nein |
| H2 mit Trend, Stop ≥ 0,6 % | 2 500 | −0,260 | −0,043 | −0,477 | 0,217 | 39 % | −0,311 (α 0,025) | nein |
| H1 alle (nur berichtet) | 5 513 | −0,325 | −0,043 | | 0,282 | | | – |
| H1 gegen Trend (nur berichtet) | 2 852 | −0,314 | −0,029 | | 0,285 | | | – |
| H2 alle (nur berichtet) | 5 054 | −0,257 | −0,040 | | 0,217 | | | – |
| H2 gegen Trend (nur berichtet) | 2 625 | −0,256 | −0,039 | | 0,217 | | | – |

Jedes Jahr negativ (H1: −311 / −271 / −338 R; H2: −202 / −206 / −242 R).

## Urteil
VERWORFEN. Der Abpraller an TIMs Zonen hat schon **vor Kosten** keinen Vorteil (−0,03 bis −0,05 R je Trade);
der Tagestrend trennt nicht (mit ≈ gegen). Der Live-Befund vom 08.12. (spät + Tagestrend +51 R / 89 Trades) war
eine Eigenschaft des Abwärtsmarkts dieser Wochen, nicht der Zonen.

## Lehre / nicht wiederholen
- Kein weiterer Versuch "Abpraller an TIMs Zonen + Trendfilter" mit anderer Stop-/Ziel-Größe auf 2020–22
  (gleiche Jahre wären angepasst).
- Die Zonen allein (nur Preis) tragen keine Richtung; ein Vorteil müsste von woanders kommen (Orderflow nur live,
  oder ein reiner Trendansatz ohne Zonen).

## Commit-Zuordnung (Sign-off-Rebase 08.12.2026 23:40 Ortszeit, Inhalt gleich)

Die Zwischenstände in PR #489 wurden zum Nachtragen der DCO-Unterschrift neu geschrieben (Uzis Karte "merge 489"). Alte → neue Kennung:

- `f1405195` → `f1405195`
- `26a28e38` → `26a28e38`
- `45ccd7f8` → `45ccd7f8`
- `55ccb544` → `55ccb544`
- `5651295d` → `5651295d`
- `f7b34a83` → `f7b34a83`
- `b721f021` → `b721f021`
- `f04766cc` → `f04766cc`
- `7d6ef59b` → `7d6ef59b`
- `dc76cfce` → `4c7ca45a`
- `91a3504f` → `b222292c`
- `34c3dc73` → `1269f8ae`
- `0410b885` → `106abcb6`
- `ca60ee65` → `5800d672`
- `a0dc9834` → `9c8fdbd3`
- `9b3ecf9d` → `c891d99a`
