# S46 – Bestätigung Wochenzone auf 2024 (Präregistrierung 1.0)

Eingefroren vor dem Lauf. Eine einzige Hypothese, eine Prüfung.

**Regel (unverändert aus S45/1.0):** `WOCHE_HL|LIMIT_ZONE|ALLE`. Eine 30-m-Kerze schließt mindestens 0,1 ATR jenseits
von Vorwochen-Hoch oder -Tief, mit RV ≥ 1,5 und Delta in Richtung. Danach Limit-Order an der Zone, gültig 4 h.
Stop mindestens eine halbe Tagesspanne, Ziel nächste Zone 1,5–3 R, Halten höchstens 72 h. Kosten wie S45.

**Warum:** In S45 hat die Regel im Training (2020–2023) alle Vorstufen bestanden: n 127, netto +0,32 R, Bootstrap > 0,
jedes Jahr positiv, Zufallskontrolle. Nur die Holm-Hürde über 80 Versuche hat sie knapp verfehlt (0,08). Die Regel wurde
als beste von 80 ausgewählt, das Trainingsergebnis ist deshalb zu gut. 2024 wurde für diese Familie noch nie gerechnet
und ist die erste unabhängige Prüfung.

**Hürde 2024 (einmal):** n ≥ 20, Netto-R > 0 und mit doppelten Kosten > 0. Keine Änderung an Regel oder Hürde.

**Danach:** Besteht sie, wie von Uzi am 05.12.2026 per Karte gewählt ("erst 2025, dann live"): einmal 2025 mit derselben
Hürde, dann Pflicht Live-Papier (≥ 30 Trades, Netto-R > 0). Besteht sie nicht, ist die Wochenzonen-Familie für 2024 verbraucht.
Echtgeld gesperrt.

Lauf: `python -m src.research_lab.studies.s46 check2024 --daten … --funding … --out s46_2024.json`

## Ergebnis (05.12.2026, Code 400d384, nach dem Einfrieren angehängt)
**Nicht bestanden.** 2024: n 49, brutto +0,05 R, netto −0,01 R, doppelte Kosten −0,07 R, Bootstrap-Untergrenze −0,29,
Ziel erreicht 18 %. Der Trainingsvorteil (+0,32 R) war Auswahlglück unter 80 Versuchen. 2024 ist für die
Wochenzonen-Durchbruch-Familie verbraucht; 2025 bleibt ungeöffnet.
Stand der Suche: S44 + S45 + S46 = 81 gezählte Versuche, kein belegtes Muster.
