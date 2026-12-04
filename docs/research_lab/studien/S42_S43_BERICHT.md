# S42 und S43 – Bericht (Läufe 04.12.2026, PS5)

Code-Stand der Läufe: 3d69ffd (S42-Regeln unverändert seit Einfrieren 0d2f216). Daten: BTCUSDT-Perp-aggTrades
2020-01-01 bis 2024-12-31, 1.827 von 1.827 Tagen geladen und prüfsummengeprüft, keine Lücke. Holdout 2025 nicht gelesen.
Alle Läufe sind hier aufgeführt; keiner wurde wiederholt oder verworfen. Ausgaben auf der PS5 unter
`~/tim-research/results/s42/` (SHA-256-Präfix: s42_count 976b5aaf, s42_train ca57bb92, s43_modell 9aae7aed,
s43_train f6896c3e, s43_valid 0b4e7a9a).

## S42 – Auktions-Muster als Handelsregel

STATUS: FAIL (Training, kein Muster bestanden; keine Validierung gerechnet)

| Muster | n Training | brutto R | Kosten R | netto R | Bootstrap-Untergrenze 90 % | Urteil |
|---|---|---|---|---|---|---|
| M1 Absorption an der Zone | 84 | +0,16 | 0,26 | −0,10 | −0,30 | nicht prüfbar (n < 100) |
| M2 Fehlausbruch | 480 | +0,02 | 0,19 | −0,17 | −0,24 | nicht bestanden |
| M3 Erschöpfung am Extrem | 261 | −0,02 | 0,23 | −0,25 | −0,34 | nicht bestanden |

Befund: Auch mit echtem Footprint, relativem Volumen je Tageszeit, 30-m-Kerzen und Mindest-Stop 0,6 % liegt der
Brutto-Vorteil bei null; die Kosten machen alle Muster negativ. Das bestätigt E5/E13 (S35a, S36) auf neuer Datengrundlage.
Zufallskontrolle und Holm wurden nicht gerechnet, weil kein Muster die ersten drei Bedingungen erfüllte.

## S43 – KI lernt Rückblick-Trades

STATUS: FAIL (Prüfung 2024 nicht bestanden)

- Markiert wurden 69.625 Kerzen 2020–23; im Rückblick hätten 31,6 % (Long) bzw. 31,0 % (Short) +2 R vor −1 R erreicht.
- Im Training (dort gelernt, nur beschreibend): 634 Trades, Trefferquote 40,5 % gegen 31,3 % Basis, netto +0,02 R,
  mit doppelten Kosten −0,19 R, Jahres-Weglassprobe nicht stabil.
- **Prüfung 2024 (ungesehen, einmal):** 131 Trades, Trefferquote 32,1 % gegen Basis 31,3 % (p = 0,46), brutto −0,02 R,
  netto −0,26 R, mit doppelten Kosten −0,50 R. Nicht bestanden.
- Stärkste Gewichte: Lage zu Vortages-VAL/POC/Tief und Netto-Fluss der letzten 8 Stunden; ihr Effekt im Training trägt
  nicht ins Folgejahr.

RISKS: Ein lineares Modell kann nicht-lineare Zusammenhänge übersehen; ein anderes Modell wäre eine neue Studie mit
eigenem Prüfjahr (2024 ist jetzt verbraucht). Feines Orderbuch fehlt rückwirkend.
NEXT: Keine Validierung/Holdout. Orderbuch-Merkmale nur vorwärts (Recorder); TIM-2.0-Live-Heatmap als eigenes Thema.
