"""SNIPE-1: Uzis Trading-Stil als Papier-Engine (Uzi 05.12.2026 "go engine", "bauen").

Uzi 05.12.2026: "Orderflow-Snipe-Entry mit Safety-SL angepasst auf Daily-Basis und guten TPs". Abgeglichen mit dem
Orderflow-Bootcamp und der Kursbibliothek (Projektdatei ``analysen/uzi-stil-bootcamp-2026-12-05/``):

1. Tageskarte (``engine.day_card``): 3 bis 5 große Zonen des Tages, jede mit mindestens zwei unabhängigen Gründen
   (Optionen, Vortag, Woche, nackter POC, Sitzung, Orderflow ...), dazu die Tagesrichtung.
2. Grab (``engine.grab``): eine geschlossene 15m-Perp-Kerze sticht durch eine Kartenzone, holt die Liquidität dahinter
   (Volumen über dem Tagesmittel, große Gegen-Orders oder Gegen-Delta im Docht) und schließt zurück in der Zone.
   Ein Schluss jenseits der Zone ohne Rückkehr ist ein Ausbruch: die Zone gilt für den Rest des Tages als gebrochen.
3. Setup-Karte (``engine.setup``): Einstieg als Limit beim Rücklauf an die Zone (nicht im Docht), Stop hinter dem
   Grab-Extrem plus Tagesrauschen, Ziel 1 nächste Zone, Ziel 2 die große Zone dahinter; nur wenn Ziel 1 mindestens
   ``MIN_RR`` mal so weit weg ist wie der Stop. Note A/B, gegen die Tagesrichtung höchstens B. Ein Satz Begründung.
4. Papierkonto (``engine.play``): festes Risiko, Hebel höchstens 10x, Hälfte an Ziel 1, Rest bis Ziel 2, höchstens
   drei Tage, Zeitstopp, Gebühren und Funding. Jede Entscheidung steht im Protokoll (Hash-Kette), bevor ihr Ausgang
   bekannt ist; Ergebnisse werden angehängt, nie überschrieben.

Nur Papier. Nichts hier platziert Orders, der Live-Trader liest es nicht. Regeln und Zahlen sind vor dem ersten
Ergebnis festgelegt (``RULES``) und werden während des Laufs nicht nachgestellt; Urteil frühestens nach 30 Setups.
"""

RULE = "SNIPE-1/0.1"
SCHEMA = "tim_snipe/1"
