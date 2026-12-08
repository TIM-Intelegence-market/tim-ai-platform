# S48: Bericht Preis-Wirkung und Absorption

Lauf 07.12.2026, Regeln wie in `S48_PREIS_WIRKUNG_ABSORPTION_PRAEREGISTRIERUNG.md` (Regelversion 1.0),
110 Trainingstage BTCUSDT (jeder 10. Tag, 2020-01-01 bis 2022-12-26). Zahlen: `docs/research_lab/reports/s48_report.json`.

## Urteil: verworfen in dieser Form

- Einstieg B (bestätigt, wie im Video): Absorption bringt nichts. Verkauf-Absorption long
  −1,1 / −0,4 / −3,2 bps nach 15 / 30 / 60 Min (308 Fälle), Kauf-Absorption short −1,9 / −1,1 / +0,9 bps
  (299 Fälle). Kein Intervall liegt über 0.
- Einstieg A (sofort): Verkauf-Absorption long +3,0 / +4,4 / +4,1 bps (887 Fälle), Untergrenze bei 15 und
  30 Min knapp über 0. Das ist ein Fünftel der Kosten (16 bps hin und zurück) und liegt im Bereich des
  Aufwärtstrends 2020–2022; Verkauf-Impuls liefert ähnlich (+1,0 / +3,1 / +3,9 bps).
- Kauf-Absorption short sofort: um 0.

## Grenzen

- Minutenfenster auf BTC Spot, nicht Nasdaq-Futures mit Sekunden-Fenstern wie im Video.
- Stichprobe, nicht alle Tage; Validierung und Holdout nicht angefasst.
- Die Kennzahl selbst bleibt als Beobachtung in `src/orderflow/metrics.py` (`price_impact_efficiency`).
