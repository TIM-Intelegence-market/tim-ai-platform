# S49: Bericht früher Einstieg bei Erschöpfung am Zonenrand

Lauf 08.12.2026 am Mac (nur lesend), Regeln `zonen-frueh/1` mit Nachtrag 1.1, Code-Stand 45ccd7f8. Daten: 348
Zonenbesuche aus `tim_level_watch` (12.11.–08.12.2026), 1-Minuten-Kerzen ohne Lücke, Footprint und alle großen
Orders ab 100.000 USD (65.878) aus der eigenen Datenbank. Ein erster Lauf mit Code-Stand 1.0 ist ungültig (vor den
Prüfbefunden) und zählt nicht.

## Urteil: verworfen als Regel

| Gruppe | Trades | Summe netto R | Mittel | brutto R | Kosten je Trade | Protokoll-Kosten | Stress |
|---|---|---|---|---|---|---|---|
| F (früh, alle) | 34 | −10,76 | −0,32 | −0,5 | 0,30 R | −14,87 | −29,24 |
| F_T (früh, mit Tagestrend) | 10 | −2,30 | −0,23 | 0,0 | 0,23 R | −3,15 | −6,30 |
| S (spät, Zonen-Urteil roh) | 13 | −4,29 | −0,33 | −2,29 | 0,15 R | −4,92 | −7,55 |
| S_T (spät, mit Tagestrend) | 3 | −0,16 | −0,05 | +0,25 | 0,14 R | −0,28 | −0,81 |

- Kein Kandidat: F und F_T liegen netto unter 0, die Untergrenzen deutlich unter 0 (F −0,91, F_T −1,05).
- Gepaart auf den 34 Besuchen mit Früh-Trade: früh −10,76 R, spät auf denselben Besuchen −2,51 R.
- Vor Kosten ist früh etwa bei null (−0,5 R auf 34 Trades). Die Kosten fressen den Rest: der frühe Stop liegt eng am
  Extrem, die Kosten je Trade sind doppelt so groß wie beim späten Einstieg (0,30 R statt 0,15 R).
- 41 % der Früh-Trades lagen in Zonen, die danach durchbrochen wurden: Die Erschöpfung der großen Orders plus
  kippendes Delta über 15 Minuten trennt gehaltene von gebrochenen Zonen nicht.
- Referenzfall 08.12. (getrennt, zählt nicht): die Regel hat dort **keinen** Früh-Trade ausgelöst; der späte Short
  brachte +2,09 R.

## Warum der Referenzfall nicht auslöste

Diagnose am Mac (nur lesend), Besuch 08.12. 12:16:34–12:31:45 UTC: An allen Prüfpunkten (12:20, 12:25, 12:30)
scheitert die Erschöpfung. In TIMs eigenen Daten (Binance **Spot**) kamen die größten Käufe (10,5 / 8,8 / 7,4 BTC)
erst 12:15–12:16, also im Fenster "jetzt", und das Spot-Delta blieb positiv (+91 / +43 / +20 BTC). Die Zeichen aus der
Short-Nachanalyse (238 BTC beim Ausbruch, dann 6 BTC, Delta kippt 13:20 Ortszeit) stammen sehr wahrscheinlich aus dem
Perp-Markt (Kreise im Chart). Vermutung, nicht nachgeprüft: Für Uzis Art zu lesen ist der Perp-Orderflow die
richtige Quelle; das Zonen-Urteil und dieser Schatten lesen bisher nur Spot.

## Grenzen

- Nur Live-Daten Nov./Dez. 2026, fast nur Abwärtsmarkt; dieselben Besuche wurden schon für frühere Varianten
  (früh am Rand, Bestätigungskerze, Trendfilter, USDT.D) benutzt. Ein Nein ist hier belastbarer als ein Ja wäre.
- 1-Tages-Kerzen in der Datenbank haben Lücken (u. a. 03.12., 07.12.); betrifft nur die Trend-Gruppen.
- Funding nicht gerechnet (höchstens 24 Stunden je Trade).

## Was bleibt

- Der Live-Schatten (`src/dashboard/zonen_frueh.py`, Datei `tim_zonen_frueh.json`) bleibt wie vorab festgelegt
  als reine Beobachtung, mit Block im Sonntagsbericht. Am Zonen-Urteil ändert er nichts.
- Lehre für die Familie "früher rein": Auch vor Kosten bringt der frühe Einstieg hier nichts (brutto um 0). Ein
  anderer Stop oder ein anderes Ziel schafft daraus keinen Vorteil, es verteilt nur die Kosten anders. Was fehlt, ist
  ein Merkmal, das gehaltene von gebrochenen Zonen **vor** dem Ende des Besuchs trennt; 15 Minuten große Orders plus
  Delta tun das nicht.

Hinweis: zitierte Commit-Kennungen dieses PRs wurden am 08.12.2026 neu geschrieben (Sign-off); Zuordnung alt → neu in `S51_BERICHT.md`.
