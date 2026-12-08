# S50: Bericht Erschöpfung mit Futures-Orderflow

Lauf 08.12.2026 am Mac (nur lesend), Code-Stand b721f021, Regeln `S50_ERSCHOEPFUNG_PERP_PRAEREGISTRIERUNG.md`.
Futures-Mitschnitt `data/perp_flow` (28 Tage, 0 Lücken im Zeitraum), einheitliche Untergrenze für große Orders
F = 1,53 Mio USD (18.510 Orders).

## 1. Referenzfall 08.12. (nur Anschauung)

Futures je 5 Minuten (UTC, Delta / große Käufe / große Verkäufe, BTC): 12:15 +697 / 262 / 42, **12:20 −340** / 0 / 33,
**12:25 −425** / 0 / 318, 12:30 −73 / 50 / 0. Spot zeigte das nicht (Delta positiv bis 12:30).

- Die Futures-Daten zeigten die Wende ab 12:20 UTC (13:20 Ortszeit): große Käufe weg, Delta kippt, große Verkäufe.
  TIMs später Einstieg kam 12:31. Uzis Beobachtung stimmt also mit den Futures-Daten überein, nicht mit Spot.
- Die Regel hätte trotzdem nicht ausgelöst: Die 262 BTC Käufe kamen kurz vor Besuchsbeginn (12:16:34), "Druck in der
  Zone seit Besuchsbeginn" blieb 0. Die 15-Minuten-Erschöpfung wäre erst um 12:35 erfüllt gewesen.

## 2. Alle Besuche: verworfen

| Gruppe | Trades | Summe netto R | brutto R | Kosten je Trade | Protokoll | Stress | in später gebrochenen Zonen |
|---|---|---|---|---|---|---|---|
| P (Futures, alle) | 50 | −29,49 | −13,0 | 0,33 R | −36,41 | −59,83 | 60 % |
| P_T (Futures, mit Tagestrend) | 14 | +2,00 | +6,0 | 0,29 R | +0,65 | −4,71 | 57 % |
| S (spät, Spot) | 13 | −4,29 | −2,29 | 0,15 R | −4,92 | −7,55 | |

- Kein Kandidat. P ist klar schlechter als spät (gepaart −29,49 R gegen −5,54 R auf denselben 50 Besuchen).
- P_T ist die einzige Gruppe im Plus, aber nur 14 Trades an 12 Tagen, Untergrenze −0,69, unter doppelten Kosten im
  Minus, fast nur Abwärtsmarkt (14 Shorts). Kein Beleg, höchstens ein Hinweis.

## Lehre

- Futures sind für Uzis Lesart die richtige Quelle (Referenzfall), aber die Regel "15 Minuten versiegt + Delta"
  reagiert zu langsam und verlangt Druck innerhalb des Besuchs, der oft schon davor kam.
- Ein Nachstellen der Fenster am Referenzfall wäre Anpassen an einen Fall; nicht gemacht.

Hinweis: zitierte Commit-Kennungen dieses PRs wurden am 08.12.2026 neu geschrieben (Sign-off); Zuordnung alt → neu in `S51_BERICHT.md`.
