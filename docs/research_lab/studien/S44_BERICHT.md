# S44 – Bericht Training (05.12.2026)

Code a0e3ac9 (S44/1.0), PS5, BTCUSDT-Perp 2020–2023, 0 fehlende Tage. **Ergebnis: 0 von 40 Regeln bestanden.**
2024 und 2025 wurden dadurch nicht gerechnet und bleiben unverbraucht.

- Keine Regel erreichte netto > +0,15 R mit positiver Bootstrap-Untergrenze; Zufallskontrolle/Holm daher nicht nötig.
- Beste: Vorwoche H/L, ANNAHME, ohne Filter: n 207, brutto +0,20 R, netto +0,11 R, doppelte Kosten +0,03 R,
  Bootstrap-Untergrenze −0,03. Danach Vorwoche ANNAHME Trend (+0,08), Vortag VA RETEST/ANNAHME Trend (+0,06).
- Alle GRAB-Varianten (Liquidity Grab mit Rückkehr) netto zwischen +0,02 und −0,22 R; die meisten negativ.
- Kosten (Gebühren, Schlupf) etwa 0,09 R je Trade bei Stop ≥ 0,5 Tagesspanne.

Folgerung: Durchbruch mit Volumen und Weiterlaufen liegt vor Umkehr nach Grab; daraus S45 (Limit-Einstieg an der Zone),
Holm dort über 80 Versuche. Ergebnisdatei PS5: results/s42/s44_train.json (+ .trades.json).
