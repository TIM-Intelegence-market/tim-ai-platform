"""English pages and data for the public read-only view (src/dashboard/public_server.py).

The Control Center stays German. The public view has its own English pages:
the interactive chart (same chart code, ``data-lang='en'``) and a summary of
the paper plan journals. The chart data from ``build_live_chart`` carries a few
German labels and notes; ``english_chart_model`` translates the known ones and
replaces any note it does not know by a neutral English line, so no German text
reaches a visitor through the API either.
"""

from __future__ import annotations

import base64
import hashlib
import re
import time
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from src.dashboard.ai_trades import CSS as AI_TRADES_CSS
from src.dashboard.journal_active import CSS as JOURNAL_ACTIVE_CSS
from src.dashboard import journal_more
from src.dashboard import paper_pause
from src.dashboard.journal_active import METHOD_KEYS, METHODS, method_body, pause_banner
from src.dashboard.journal_active import page_body as active_page_body
from src.dashboard.chart_live import SYMBOL_NAMES, SYMBOLS, VIEW_TIMEFRAMES, tab_label
from src.dashboard.chart_model import _time
from src.dashboard.helpers import _safe
from src.dashboard.layout import CSS, EXTRA_CSS
from src.dashboard.legend import chart_legend
from src.dashboard.pages.chart import APP_SRC, LIB_PATH
from src.dashboard.plan_journal import FILLED, OPEN, RULE_LEVEL, RULE_STRUCT, RULE_TIM, RULE_VP, summary

LOCAL = ZoneInfo("Europe/Berlin")
DISCLAIMER = ("Research, not financial advice. Observation and paper tracking only: no orders, no recommendations. "
              "Data: public Binance candles and TIM's own analysis; the view can be delayed or incomplete.")
# Uzi 07.12.2026 ("die seite rausnehmen"): the chart reading page is switched off, not deleted. True brings back
# its menu entry and the page; the AI overlay layout, its data and the analysis log (/analyses) stay as they are.
READING_PAGE_ON = False
NAV = (("/chart", "Chart"), ("/guide", "Layout guide"), ("/bitcoin", "Bitcoin analysis"), ("/desk", "Market read"), ("/reading", "Chart reading"), ("/analyses", "Analysis log"), ("/group", "Group view"), ("/journal", "Paper journal"))  # /live is off the menu (Uzi 26.12.2026: no real money for now)
REPO = "https://github.com/TIM-Intelegence-market/tim-ai-platform"

GROUPS_EN = {
    "usdtd_swing": "USDT.D: swing highs and lows with value", "usdtd_sr": "USDT.D: latest support and resistance",
    "usdtd_ema": "USDT.D: EMA 20 and EMA 50",
    "overview": "TIM overview (zones from all layers)",
    "monday": "Weekend and Monday (high, low)", "elliott": "Elliott wave (one possible count, 1h, 4h, day)",
    "day": "Day (1D)", "week": "Week (1W)", "month": "Month (1M)", "quarter": "Quarter (1Q)", "year": "Year (1Y)",
    "vwap": "VWAP (week, month, quarter, year)", "vwap_bands": "VWAP bands week (±1σ, ±2σ, shaded)", "naked": "naked POC",
    "absorb": "Summed bubbles (orders at one price added up, as a line)",
    "running": "running POCs", "session": "Sessions", "ib": "Initial Balance",
    "structure": "BOS / MSS", "trend": "Trend lines", "fib": "Fibonacci (last swing)", "tpo": "TPO (day profile)",
    "tpo_month": "TPO month (time, 4h blocks, 50 $ rows)",
    "vp": "Volume Profile (day, real trades)", "fp": "Footprint (bid × ask)",
    "bubbles": "Volume bubbles (large market orders; perp: Binance + Bybit)",
    "bubbles_exo": "Market order bubbles, Exo style (medium ×3, large ×4.5)",
    "tape": "Big order zones (several large market orders at one price: count | buy share)",
    "monkey": "Monkey Bands (heavier side of the order book, up to 6 exchanges, BTC only)",
    "depth": "Live order book at the right edge (limit orders: red sell, green buy)",
    "vp_range": "Volume profile range (240 candles, 130 rows, VA 70 %, nodes)",
    "vpoc": "VPOC per candle (delta side, 50 % threshold, trapped)",
    "plans_lagebild": "Market picture trades (one overall verdict, paper)", "plans_gehirn": "AI brain trades (paper)",
    "plans_short": "Old rule plans 15m", "plans_mid": "Old rule plans 1h", "plans_long": "Old rule plans 1D",
    "plans_old": "TIM plans, test versions 30m",
    "gamma": "Options gamma (Deribit)",
    "gamma_ob": "Gamma levels with an order book wall nearby",
    "gex": "Options per strike: open interest, model GEX, 24 h volume (calls blue / puts orange, Deribit)",
    "reading": "TIM reading, English (login only)", "reading_de": "TIM reading, German (login only)",
    "liq": "Liquidation heatmap (estimate)",
    "liqev": "Liquidations (real, Binance + Bybit)",
    "cvd": "CVD spot vs. perp", "delta": "Delta volume per candle (chosen market)", "oi": "Open interest per venue (Binance, Bybit) + Z-score (7.5 d, Binance only)",
    "funding": "Funding rate (Binance perp)", "premium": "Coinbase premium (USD vs. USDT)",
    "dominance": "BTC and USDT dominance (daily)",
    "macro": "Release dates (US CPI, FOMC)",
}
# Ordered (pattern, replacement) pairs for labels, names and notes of the drawings.
TEXT_EN: tuple[tuple[str, str], ...] = (
    (r"^Summe (\S+) Käufe$", r"\1 bought"),
    (r"^Summe (\S+) Verkäufe$", r"\1 sold"),
    (r"^(\d+) große Market Orders in (\d+) min am selben Preis, zusammen (\d+) BTC \(größte (\d+)\); Anzeige, kein Signal$",
     r"\1 large market orders within \2 min at one price, \3 BTC together (largest \4); display, not a signal"),
    (r"POC lfd\.", "POC (running)"),
    (r"\blfd\.", "running"),
    (r"Trend Hochs", "Trend highs"),
    (r"Trend Tiefs", "Trend lows"),
    (r"\bStruktur\b", "Structure"),
    (r" gebrochen\b", " broken"),
    (r"^Vortag ", "Prior day "),
    (r"^Wochenende\b", "Weekend"),
    (r"^Montag\b", "Monday"),
    (r"^(Weekend|Monday) Hoch$", r"\1 high"),
    (r"^(Weekend|Monday) Tief$", r"\1 low"),
    (r"^Vorwoche ab ", "Prior week from "),
    (r"(^|· )Vormonat ", r"\1Prior month "),
    (r"(^|· )Vorquartal ", r"\1Prior quarter "),
    (r"(^|· )Vorjahr ", r"\1Prior year "),
    (r"aus Tageskerzen geschätzt", "estimated from daily candles"),
    (r"aus Wochenkerzen geschätzt, Ränder ungefähr", "estimated from weekly candles, edges approximate"),
    (r"^VWAP Woche ab ", "VWAP week from "),
    (r"^VWAP Monat ab ", "VWAP month from "),
    (r"^VWAP 12 Monate", "VWAP 12 months"),
    (r"^VWAP Quartal ab ", "VWAP quarter from "),
    (r"^VWAP Jahr ab ", "VWAP year from "),
    (r", Band ([+−]\dσ)$", r", band \1"),
    (r", echte Trades$", ", real trades"),
    (r"unberührter Volumen-POC \(vPOC\)", "untouched volume POC (vPOC)"),
    (r"unberührter TPO-POC \(Zeit, 30m-Perioden\)", "untouched TPO POC (time, 30m periods)"),
    (r" \(Schätzung aus Kerzen\)", " (estimated from candles)"),
    (r", aus (\w+)-Kerzen(?=,|$)", r", from \1 candles"),
    (r", Näherung aus den gezeigten Kerzen(?=,|$)", ", approximation from the shown candles"),
    (r", Näherung aus (\w+)-Kerzen(?=,|$)", r", approximation from \1 candles"),
    (r", aus allen Einzeltrades bis (\d\d\.\d\d\. \d\d:\d\d UTC)(?=,|$)", r", from every single trade until \1"),
    (r", Trades nicht aktuell eingelesen(?=,|$)", ", trades not read up to now"),
    (r", keine frischen Trades(?=,|$)", ", no fresh trades"),
    (r", Trades seit dem Anker noch nicht alle eingelesen(?=,|$)", ", trades since the anchor not all read yet"),
    (r", Trades reichen nicht bis vor den Anker(?=,|$)", ", trades do not reach back to the anchor"),
    (r", Trades seit dem Anker lückenhaft(?=,|$)", ", trades missing since the anchor"),
    (r"unberührter Tages-POC", "untouched daily POC"),
    (r"laufendes Tagesprofil", "running day profile"),
    (r"laufendes Wochenprofil", "running week profile"),
    (r" \(läuft\)", " (running)"),
    (r"Initial Balance \(90 min ab 00:00 UTC\)", "Initial Balance (first 90 min from 00:00 UTC)"),
    (r"Schlusskurs jenseits des bestätigten Swings", "Close beyond the confirmed swing"),
    (r"BOS-Ziel", "BOS target"),
    (r"^Bruch des Swings, per Schlusskurs \(Docht zählt nicht\)", "Break of the swing, by the close (a wick does not count)"),
    (r"^Bruch des (Strong Low|Strong High), per Schlusskurs \(Docht zählt nicht\)", r"Break of the \1, by the close (a wick does not count)"),
    (r"^Trend aufwärts; Schlusskurs darunter = MSS", "Uptrend; a close below = MSS"),
    (r"^Trend abwärts; Schlusskurs darüber = MSS", "Downtrend; a close above = MSS"),
    (r"^Schlusskurs darüber = BOS", "A close above = BOS"),
    (r"^Schlusskurs darunter = BOS", "A close below = BOS"),
    (r"durch die letzten zwei Swing-Hochs \((\d+) Kerzen je Seite\)", r"through the last two swing highs (\1 candles per side)"),
    (r"^Long-Fib Swing-Tief → Hoch \(Docht\), Zone, kein Signal", "Long fib, swing low → high (wicks), zone, not a signal"),
    (r"^Short-Fib Swing-Hoch → Tief \(Docht\), Zone, kein Signal", "Short fib, swing high → low (wicks), zone, not a signal"),
    (r"durch die letzten zwei Swing-Tiefs \((\d+) Kerzen je Seite\)", r"through the last two swing lows (\1 candles per side)"),
    # Options gamma levels (gamma_data.py).
    (r"^(Opt )?EM hoch ", r"\1EM high "),
    (r"^(Opt )?EM tief ", r"\1EM low "),
    (r"^Modell-GEX wechselt hier das Vorzeichen: darunter negativ, darüber positiv \(bis zur nächsten Nullstelle(?:, nächste von (\d+) Nullstellen)?; Annahme, keine Messung\)$",
     "model GEX changes sign here: negative below, positive above (up to the next zero crossing; an assumption, not a measurement)"),
    (r"^Modell-GEX wechselt hier das Vorzeichen: darunter positiv, darüber negativ \(bis zur nächsten Nullstelle(?:, nächste von (\d+) Nullstellen)?; Annahme, keine Messung\)$",
     "model GEX changes sign here: positive below, negative above (up to the next zero crossing; an assumption, not a measurement)"),
    (r"^größtes Call-Gamma über dem Preis, wandert mit dem Preis$", "largest call gamma above the price, moves with the price (estimate)"),
    (r"^größtes Put-Gamma unter dem Preis, wandert mit dem Preis$", "largest put gamma below the price, moves with the price (estimate)"),
    (r"^(Opt )?Call-OI-Wand$", r"\1Most open calls"),
    (r"^(Opt )?Put-OI-Wand$", r"\1Most open puts"),
    (r"^größter offener (Call|Put)-Bestand über dem Preis \((\d+) (\w+)\)$", r"largest \1 open interest above the price (\2 \3)"),
    (r"^größter offener (Call|Put)-Bestand unter dem Preis \((\d+) (\w+)\)$", r"largest \1 open interest below the price (\2 \3)"),
    (r"^Hauptverfall (\S+) \((\d+) % des OI\)$", r"main expiry \1 (\2 % of open interest)"),
    (r"^erwartete Bewegung bis Verfall, ATM-IV ([\d.]+) %$", r"expected move until expiry, ATM IV \1 %"),
    (r"^Früherer Stand bis (\S+) (\S+) Uhr \(TIMs Deribit-Aufzeichnung\); geglättet: (\d+) kürzere Wechsel unter 15 Min nicht gezeichnet$",
     r"Earlier position, stood here until \1 \2 (TIM's Deribit recording); smoothed: \3 shorter changes under 15 min not drawn"),
    (r"^Früherer Stand bis (\S+) (\S+) Uhr \(TIMs Deribit-Aufzeichnung\)$", r"Earlier position, stood here until \1 \2 (TIM's Deribit recording)"),
    (r"^Früherer Stand bis (\S+) (\S+) Uhr \(Kaufmauer im Orderbuch, TIMs Aufzeichnung\)$", r"Earlier zone, stood here until \1 \2 (buy wall in the order book, TIM's recording)"),
    (r"^Früherer Stand bis (\S+) (\S+) Uhr \(Verkaufsmauer im Orderbuch, TIMs Aufzeichnung\)$", r"Earlier zone, stood here until \1 \2 (sell wall in the order book, TIM's recording)"),
    # Gamma zones with an order book wall (gamma_zones.py).
    (r"^Gamma-Zone ", "Gamma zone "),
    (r"^Gamma-Level (.+?) bei ([\d.,]+) mit Kaufmauer im Orderbuch: ([\d.,]+) BTC \(([\d,]+) Mio \$\), ([\d,]+)-fach über üblich, steht seit (\S+) (\S+) Uhr\. Aufträge können jederzeit zurückgezogen werden\.$",
     r"Gamma level \1 at \2 with a buy wall in the order book: \3 BTC (\4 m$), \5× the usual size, standing since \6 \7. Orders can be pulled at any time."),
    (r"^Gamma-Level (.+?) bei ([\d.,]+) mit Verkaufsmauer im Orderbuch: ([\d.,]+) BTC \(([\d,]+) Mio \$\), ([\d,]+)-fach über üblich, steht seit (\S+) (\S+) Uhr\. Aufträge können jederzeit zurückgezogen werden\.$",
     r"Gamma level \1 at \2 with a sell wall in the order book: \3 BTC (\4 m$), \5× the usual size, standing since \6 \7. Orders can be pulled at any time."),
    # Estimated liquidation clusters (liquidation_data.py).
    (r"^Liq-Cluster oben \(Modell\)$", "Liq cluster above (model)"),
    (r"^Liq-Cluster unten \(Modell\)$", "Liq cluster below (model)"),
    (r"^stärkste geschätzte Short-Liquidationen über dem Preis$", "strongest estimated short liquidations above the price"),
    (r"^stärkste geschätzte Long-Liquidationen unter dem Preis$", "strongest estimated long liquidations below the price"),
)
NOTES_EN: tuple[tuple[str, str], ...] = (
    (r"^Gamma-Level mit Orderbuch-Mauer: (\d+), Berührungen (\d+) \((\d+) gehalten, (\d+) gebrochen\), Urteil ab (\d+); Zählung ohne Vergleichsgruppe, kein Beleg für Halt\.$",
     r"Gamma levels with an order book wall nearby: \1, touches \2 (\3 held, \4 broken), verdict from \5; counted without a comparison group, no evidence of holding. Display only, not a signal."),
    (r"^Gamma-Level mit Orderbuch-Mauer: (\d+)\.$", r"Gamma levels with an order book wall nearby: \1. Display only, not a signal."),
    (r"^Gamma-Zonen: kein Gamma-Stand\.$", "Gamma zones: no gamma snapshot, zones hidden."),
    (r"^Gamma-Zonen: Gamma-Stand ohne gültige Zeit", "Gamma zones: gamma snapshot without a valid time, zones hidden."),
    (r"^Gamma-Zonen: Gamma-Stand ist alt", "Gamma zones: gamma snapshot is old, zones hidden."),
    (r"^Gamma-Zonen: Gamma-Stand liegt in der Zukunft", "Gamma zones: gamma snapshot time lies in the future, zones hidden."),
    (r"^Gamma-Zonen: der Orderbuch-Leser hat noch nichts gemeldet.*", "Gamma zones: the order book reader has not reported yet, zones hidden."),
    (r"^Gamma-Zonen: Ordner der Orderbuch-Aufzeichnung nicht gefunden.*", "Gamma zones: order book recording folder not found, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Aufzeichnung ist nicht lesbar.*", "Gamma zones: order book recording cannot be read (permissions or file error), zones hidden."),
    (r"^Gamma-Zonen: Ordner der Orderbuch-Aufzeichnung enthält keine Datei.*", "Gamma zones: order book recording folder holds no file, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Aufzeichnung ist beschädigt.*", "Gamma zones: order book recording is damaged and cannot be unpacked, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Archiv wird noch eingelesen.*", "Gamma zones: order book archive is still being read in, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Archiv gelesen, aber ohne.*", "Gamma zones: order book archive read, but it has no usable book update, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Zeit liegt in der Zukunft.*", "Gamma zones: order book time lies in the future, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch-Stand ist alt.*", "Gamma zones: order book is old, the recording delivers nothing new, zones hidden."),
    (r"^Gamma-Zonen: Orderbuch ohne Anschluss.*", "Gamma zones: order book out of sync (gap in the recording, waiting for a new full book), zones hidden."),
    (r"^Gamma-Zonen: Zonen-Stand ist veraltet.*", "Gamma zones: zone view is outdated, the zone reader is not running, zones hidden."),
    (r"^Gamma-Zonen: Gamma-Quellzeit widersprüchlich.*", "Gamma zones: source times of the gamma snapshot contradict each other, zones hidden."),
    (r"^Gamma-Linien auf den Perp umgerechnet.*", "Gamma lines moved to the perpetual's scale (the levels are Deribit index prices)."),
    (r"^Gamma-Linien stehen auf dem Index-Wert.*", "Gamma lines stand at the index value: distance between perpetual and Deribit index unknown."),
    (r"^Gamma-Zonen ohne bekannten Abstand.*", "Gamma zones compared without a known distance between perpetual and Deribit index: uncertain."),
    (r"^(Opt .+): geglättet, (\d+) kürzere Wechsel unter 15 Min nicht gezeichnet\.$", r"\1: smoothed, \2 shorter changes under 15 min not drawn."),
    (r"^Gamma-Zonen: Gamma-Quellzeit unbekannt.*", "Gamma zones: source time of the gamma snapshot unknown, zones hidden."),
    (r"^Gamma-Zonen: .*", "Gamma zones: hidden for a reason without an English text (see the German view)."),
    (r"^Kerzen aus der TIM-Runtime", "Candles from the TIM runtime (exchange not reachable)."),
    (r"^Keine Kerzen", "No candles for this selection."),
    (r"^Keine Tages-/Wochenlevel", "No day/week levels yet: too few closed 30m and 1h candles."),
    (r"^Volume Profile und Footprint aus echten Trades gibt es nur für (\w+)", r"Volume profile and footprint from real trades exist only for \1: TIM collects trades only there."),
    (r"^Gold über PAXG", "Gold via PAXG (tokenised gold, 1 PAXG = 1 troy ounce): trades around the clock, real gold does not; "
                         "weekend candles and thinner liquidity can shift levels against XAUUSD."),
    (r"^Monero über den Binance-Perpetual", "Monero via the Binance perpetual XMRUSDT (USD-M futures): Binance ended XMR spot "
                                            "in February 2024. The perp price can differ slightly from spot because of funding; "
                                            "display only, no paper trading."),
    (r"^Nasdaq: Footprint, Volume Profile und CVD sind eine Näherung", "Nasdaq: footprint, volume profile and CVD are an approximation from 1m candles, not real trades "
                                                                       "(volume spread evenly over the candle range, buy share from where the close sits). No bubbles, OI or funding."),
    (r"^Nasdaq-100 in Indexpunkten: Kerzen von QQQ über Twelve Data \(eigener API-Key\) mal ([\d,]+)",
     r"Nasdaq-100 in index points: QQQ candles via Twelve Data (TIM's own API key) times \1 (last common daily close ^NDX/QQQ, "
     r"renewed every 6 h); usually within 0.1 % of the real index. Candles only in US trading hours (Mon-Fri 9:30-16:00 New York). "
     r"Display only, for comparison with BTC."),
    (r"^Nasdaq-100 über Twelve Data", "Nasdaq-100 via Twelve Data (TIM's own API key) as the ETF QQQ (tracks the Nasdaq-100, price about a fortieth of the index; "
                                     "the free plan does not deliver the NDX index): candles only in US trading hours "
                                     "(Mon-Fri 9:30-16:00 New York), none at weekends and overnight. No trades, no footprint, "
                                     "no paper trading; display only, for comparison with BTC."),
    (r"^Nasdaq-100 \(\^NDX\) von Yahoo", "Nasdaq-100 (^NDX) from Yahoo Finance (public, unofficial, partly delayed; no Twelve Data key stored): candles only in US trading hours "
                                         "(Mon-Fri 9:30-16:00 New York), none at weekends and overnight. Index volume is 0, no trades, no footprint, "
                                         "no paper trading; display only, for comparison with BTC."),
    (r"^Nasdaq-100: Zeitrahmen (\w+) gibt es nicht", r"Nasdaq-100: timeframe \1 is not available (the source offers 1m, 5m, 15m, 30m, 1h, 2h, 4h, 1d, 1w, 1M)."),
    (r"^Gamma-Zustand: Modell-GEX am Indexpreis (NEGATIV|POSITIV) \(Händler-Absicherung könnte Bewegungen (?:verstärken|dämpfen)\)\. Vorzeichenwechsel bei steigendem Preis \(±15 %\): (.*)\. Schätzung, Annahme: Händler long Calls, short Puts; Open Interest 8 h alt\.(?: Je nach Annahme läge das Modell-GEX zwischen −([\d,.]+) und \+[\d,.]+ Mio\. USD je 1 %\.)?(?: Level gelten für den Deribit-Index \(([\d,]+)\); Binance-Perp ([\d,]+), Abstand ([+-][\d,]+) USD\.)?$",
     lambda m: f"Gamma state: model GEX at the index price is {'NEGATIVE (dealer hedging could amplify moves)' if m[1] == 'NEGATIV' else 'POSITIVE (dealer hedging could damp moves)'}. "
               f"Sign changes as price rises (±15 %): {re.sub(r'(\d+) sehr schmale Stelle\(n\) mit unbekanntem Vorzeichen bei', r'\1 very narrow stretch(es) with unknown sign at', m[2].replace('keine', 'none'))}. Estimate, assumption: dealers long calls, short puts; open interest 8 h old."
               + (f" Depending on the assumption model GEX would lie between −{m[3]} and +{m[3]} million USD per 1 %." if m[3] else "")
               + (f" Levels are Deribit index prices ({m[4]}); Binance perp {m[5]}, distance {m[6]} USD." if m[4] else "")),
    (r"^Gamma: Quellzeit von Deribit unbekannt.*", "Gamma: Deribit source time unknown or invalid, levels hidden."),
    (r"^Modell-GEX wechselt hier das Vorzeichen \(Richtung unbekannt.*", "model GEX changes sign here (direction unknown; an assumption, not a measurement)"),
    (r"^Gamma: Deribit-Stand ist (\d+) min alt", r"Gamma: Deribit data is \1 min old, levels hidden."),
    (r"^Liquidations-Heatmap: Binance-Stand ist (\d+) min alt", r"Liquidation heatmap: Binance data is \1 min old, hidden."),
    (r"^Liquidations-Heatmap \(Kurzfrist, 5 Min, 3 Tage\)", "Liquidation heatmap (short-term, 5 min, 3 days): a model from open interest and price, not real liquidations; checked 15.12.: bright bands hit 1.5 times as often as chance (weak)."),
    (r"^Liquidations-Heatmap: Modell aus Open Interest", "Liquidation heatmap: a model from open interest and price, not real liquidations; calibrated 07.12. on 5 weeks of real Binance liquidations: bright bands hit 1.3 to 2 times as often as chance (weak)."),
    (r"^Keine großen Market Orders", "No large market orders in the shown window."),
    (r"^Noch keine Trades", "No trades from the TIM database yet (the runtime delivers them every 2 minutes)."),
    (r"^(Level \S+: )?Börse nicht erreichbar", r"\1Exchange not reachable, retrying shortly."),
    (r"^Kerzen, Footprint, Bubbles, Level, VP und TPO aus dem Perp; TIM-Pläne bleiben auf Spot-Preisen \(KI-Gehirn: Perp\) \(Spot liegt ([+-]\d+) USDT daneben\)\.",
     r"Candles, footprint, bubbles, levels, VP and TPO from the perp; TIM's plans stay on spot prices (AI brain: perp) (spot sits \1 USDT away)."),
    (r"^Kerzen, Footprint, Bubbles, Level, VP und TPO aus dem Perp.*", "Candles, footprint, bubbles, levels, VP and TPO from the perp; TIM's plans stay on spot prices (AI brain: perp)."),
    (r"^Perp-Kerzen nicht erreichbar.*", "Perp candles unreachable: spot candles with spot trades shown."),
    (r"^Perp-Trades noch nicht da", "Perp trades not there yet (the collector starts with the previous day): showing spot."),
    (r"^Open Interest: Binance-Stand älter", "Open interest: Binance data older than 3 h, hidden."),
    (r"^Open Interest je Börse \((.+), BTC\); Z-Score auf Binance\.", r"Open interest per venue (\1, BTC); Z-score on Binance."),
    (r"^Open Interest nur Binance", "Open interest Binance only (no Bybit data yet)."),
    (r"^Liquidationen: kein Mitschnitt", "Liquidations: no record of the S12 collector found, layer empty."),
    (r"^Liquidationen: nur (.+) im Mitschnitt, (.+) fehlt\.", r"Liquidations: only \1 in the record, \2 missing."),
    (r"^Liquidationen: keine Ereignisse", "Liquidations: no events in the shown window."),
    (r"^Funding Rate: Stand älter", "Funding rate: data older than 3 h, hidden."),
    (r"^Coinbase-Premium: Stand älter", "Coinbase premium: data older than 3 h, hidden."),
    (r"^Dominanz: letzter Tageswert", "Dominance: last daily value older than 3 days, hidden."),
    (r"^CVD nur Spot", "CVD spot only: no perp trades in the shown window yet."),
    (r"^CVD nur Perp", "CVD perp only: no spot trades in the shown window."),
    (r"^CVD ab (\d+)m", r"CVD from \1m."),
)
SOURCES_EN = {
    "TIM-Runtime (wie Plan-Journale)": "TIM runtime (same as the plan journals)",
    "Binance-Klines (nur Anzeige)": "Binance klines (display only)",
    "Yahoo-Finance-Kerzen (nur Anzeige)": "Yahoo Finance candles (display only)",
    "Twelve-Data-Kerzen (nur Anzeige)": "Twelve Data candles (display only)",
    "Näherung aus 1m-Kerzen (keine Einzeltrades): Volumen gleich über die Kerzenspanne verteilt, Käuferanteil = Lage des Schlusses":
        "Approximation from 1m candles (no single trades): volume spread evenly over the candle range, buy share = where the close sits",
    "Binance-Perp-Klines (nur Anzeige)": "Binance perp klines (display only)",
    "TIM agg_trades (Binance Spot aggTrades, eigene Datenbank)": "TIM agg_trades (Binance spot aggTrades, own database)",
    "Binance USD-M Perp aggTrades (BTCUSDT, öffentlich, TIM-Sammler)": "Binance USD-M perp aggTrades (BTCUSDT, public, TIM collector)",
}
_GERMAN = re.compile(r"[äöüÄÖÜß]|\b(?:und|nicht|Kerzen|keine|noch|für|aus|der|die|das)\b")


def english_text(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    for pattern, replacement in TEXT_EN:
        text = re.sub(pattern, replacement, text)
    return text


def english_note(note: Any) -> Any:
    if not isinstance(note, str) or not note:
        return note
    for pattern, replacement in NOTES_EN:
        match = re.search(pattern, note)
        if match:
            return replacement(match) if callable(replacement) else match.expand(replacement)
    return "Data note available in TIM's German view." if _GERMAN.search(note) else note


def english_chart_model(model: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(model)
    out["groups"] = {key: GROUPS_EN.get(key, value) for key, value in (model.get("groups") or {}).items()}
    out["drawings"] = []
    for d in model.get("drawings") or []:
        translated = {**d, "name": english_text(d.get("name")), "label": english_text(d.get("label")), "note": english_text(d.get("note"))}
        if "mark" in d:
            translated["mark"] = english_text(d["mark"])
        out["drawings"].append(translated)
    out["notes"] = [english_note(n) for n in model.get("notes") or []]
    plan_labels = {"Struktur 30m": "Structure 30m", "Lagebild": "Market picture", "KI-Gehirn": "AI brain", "Regel": "Rule"}

    def plan_label(text: Any) -> Any:
        suffix = next((s for s in (" (Spot)", " (Perp)") if isinstance(text, str) and text.endswith(s)), "")
        base, spot = (text[:-len(suffix)], suffix.lower()) if suffix else (text, "")
        if not isinstance(base, str):
            return text
        head, _, tail = base.partition(" ")
        name = plan_labels.get(base) or (f"{plan_labels[head]} {tail}" if head in plan_labels and tail else base)
        return name + spot
    out["plans"] = [{**p, "label": plan_label(p.get("label"))}
                    for p in model.get("plans") or []]
    if isinstance(model.get("footprint"), dict):
        out["footprint"] = {**model["footprint"], "note": english_note(model["footprint"].get("note"))}
    if isinstance(model.get("fib"), dict):
        out["fib"] = {**model["fib"], "note": english_text(model["fib"].get("note"))}
    if isinstance(model.get("bubbles"), dict):
        out["bubbles"] = {**model["bubbles"], "note": english_note(model["bubbles"].get("note"))}
    if isinstance(model.get("cvd"), dict):
        out["cvd"] = {**model["cvd"], "note": english_note(model["cvd"].get("note"))}
    if isinstance(model.get("oi"), dict):
        venue_sources = {"binance": "Binance USD-M open interest (BTCUSDT, 1h, public)", "bybit": "Bybit linear open interest (BTCUSDT, 1h, public)"}
        out["oi"] = {**model["oi"], "source": venue_sources["binance"],
                     "venues": [{**v, "source": venue_sources.get(v.get("venue"), v.get("source"))} for v in model["oi"].get("venues") or []]}
    if isinstance(model.get("liquidations"), dict):
        out["liquidations"] = {**model["liquidations"], "note": english_note(model["liquidations"].get("note")),
                               "source": "Binance forceOrder + Bybit allLiquidation (public, S12 collector, display only)"}
    symbol = str(model.get("symbol"))
    if isinstance(model.get("funding"), dict):
        out["funding"] = {**model["funding"], "source": f"Binance USD-M funding ({symbol}, public)"}
    if isinstance(model.get("premium"), dict):
        out["premium"] = {**model["premium"], "source": f"Coinbase USD vs. Binance {symbol} × Coinbase USDT-USD (1h, public)"}
    if isinstance(model.get("dominance"), dict):
        out["dominance"] = {**model["dominance"], "source": "Coin Metrics Community, CapMrktEstUSD, about 830 assets (substitute for BTC.D/USDT.D, daily)"}
    for key in ("level_source", "trade_source"):
        if key in model:
            out[key] = SOURCES_EN.get(model[key], model[key])
    out["name"] = {"BTCUSDT": "Bitcoin", "ETHUSDT": "Ethereum", "SOLUSDT": "Solana", "XMRUSDT": "Monero (XMR perp)",
                   "PAXGUSDT": "Gold (PAXG)", "NDX": "Nasdaq-100", "USDTD": "USDT dominance (USDT.D)"}.get(str(model.get("symbol")), model.get("name"))
    return out

from src.dashboard.pwa import HEAD_TAGS as PWA_HEAD_TAGS  # noqa: E402


# --- pages -------------------------------------------------------------------

def shell(title: str, active: str, body: str, extra_css: str = "", disclaimer: str = DISCLAIMER) -> str:
    """English page frame: same styles as the Control Center (so its CSP hash fits), no live script.

    A page with ``extra_css`` must be served with a CSP that hashes the longer style (``journal_csp``)."""
    nav = "".join(f"<a href='{href}'" + (" aria-current='page'" if href == active else "") + f">{label}</a>" for href, label in NAV
                  if href != "/reading" or READING_PAGE_ON)
    # Design 05.12.2026: slim top bar with the pages as tabs (as in the Control Center), the disclaimer as one
    # quiet line under it, so the content (above all the chart) starts high up, also on a phone.
    # An open tab must not show yesterday as today (26.12.2026): pages with the chart script refresh themselves, all others
    # have no script and reload every five minutes. Not a page with a form: the reload would eat what is being typed.
    reload = "" if "<script" in body or "<form" in body else "<meta http-equiv='refresh' content='300'>"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<meta name='color-scheme' content='dark'><meta name='robots' content='noindex,nofollow'>{reload}"
        f"{PWA_HEAD_TAGS}"
        f"<title>{_safe(title)} · TIM</title><style>{CSS}{EXTRA_CSS}{extra_css}</style></head><body class='pub'>"
        "<a class='skip-link' href='#main-content'>Skip to content</a>"
        "<header class='topbar'><div class='topbar__inner'><a class='brand' href='/chart' aria-label='TIM home'>TIM"
        "<small>TRADING INTELLIGENCE MACHINE</small></a>"
        f"<nav class='nav' aria-label='Main navigation'>{nav}</nav><span class='pub-badge'>Read-only</span></div></header>"
        f"<main id='main-content' class='shell' tabindex='-1'><p class='pub-disclaimer'>{_safe(disclaimer)}</p>{body}</main>"
        f"<footer class='footer'>TIM · public read-only view · research, not financial advice · <a href='{REPO}' rel='noopener noreferrer'>source code</a></footer>"
        "</body></html>"
    )


def _old_note(seconds: float | None, limit: float, de: bool) -> str:
    """A visible warning when what the page shows is older than it should be."""
    if seconds is None or time.time() - seconds <= limit:
        return ""
    when = _board_stamp(datetime.fromtimestamp(seconds, ZoneInfo("Europe/Berlin")).isoformat())
    return (f"<p class='sev sev--warn'>{'Achtung: veraltet, Stand' if de else 'Note: out of date, as of'} {_safe(when)}.</p>")


def _hero(title: str, text: str) -> str:
    return f"<div class='hero'><div><h1>{_safe(title)}</h1><p>{_safe(text)}</p></div><div class='observe'>OBSERVE • READ-ONLY</div></div>"


def desk_stamp(desk: Mapping[str, Any]) -> str:
    try:
        return datetime.fromisoformat(str(desk["generated_at"])).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")
    except (KeyError, TypeError, ValueError):
        return "?"


def desk_under_chart(desk: Mapping[str, Any] | None) -> str:
    """The market read at the bottom of the chart page (Uzi 28.12.2026), only for members, like /desk itself."""
    from src.dashboard import market_desk as md

    head = "<div class='dk-head'><h2>BTC market read</h2>{stamp}<a href='/desk'>Open with its own chart</a></div>"
    if not desk or desk.get("status") != "OK":
        inner = head.format(stamp="") + "<p class='dk-none'>The read is being computed, it appears here in a minute.</p>"
    else:
        def t(_: str, english: str) -> str:
            return english
        inner = _old_note(md.stale_since(desk), 0, False) + head.format(stamp=f"<span class='dk-stamp'>TIM read of {_safe(desk_stamp(desk))} Berlin</span>")
        inner += ("<p class='dk-note'>This read looks at the last days (value per day, 1h structure, last big move). The arrows above the chart look at the "
                  "span of the chosen view, for example only today, so the two can differ.</p>")
        inner += desk_now(desk, t) + desk_plans(desk, "en", t) + desk_topics(desk, "en")
    return f"<section class='cc-section dk-under'><div id='tc-desk' data-fresh>{inner}</div></section>"


def chart_page(symbol: str | None, timeframe: str | None, summary: str = "", below: str = "") -> str:
    from src.dashboard.chart_live import DEFAULT_SYMBOL, DEFAULT_VIEW

    symbol = symbol if symbol in SYMBOLS else DEFAULT_SYMBOL
    view = timeframe if timeframe in VIEW_TIMEFRAMES else DEFAULT_VIEW
    second = "15m" if view == "1h" else "1h"  # the second chart starts on another timeframe; the browser remembers its own

    def pane(suffix: str, pane_view: str) -> str:
        symbols = "".join(
            f"<a href='/chart?symbol={item}&amp;tf={pane_view}' data-symbol='{item}' class='tc-tab{' tc-tab--active' if item == symbol else ''}'"
            + (" aria-current='page'" if item == symbol else "") + f">{tab_label(item)}</a>"
            for item in SYMBOLS)
        frames = "".join(
            f"<a href='/chart?symbol={symbol}&amp;tf={item}' data-tf='{item}' class='tc-tab{' tc-tab--active' if item == pane_view else ''}'"
            + (" aria-current='page'" if item == pane_view else "") + f">{item}</a>"
            for item in VIEW_TIMEFRAMES)
        split = ("<button type='button' class='tc-tab' data-action='split' aria-pressed='false' title='Show a second chart next to this one (own coin, timeframe and layout)'>2 charts</button>"
                 if not suffix else "<button type='button' class='tc-tab' data-action='split' title='Close the second chart'>Close chart 2</button>")
        head = ("<div class='tc-pane' id='tc-pane'>" if not suffix else
                f"<div class='tc-pane' id='tc-pane{suffix}' hidden data-symbol='{_safe(symbol)}' data-tf='{_safe(pane_view)}'>")
        return (
            head +
            f"<nav class='tc-tabs' aria-label='Coin'>{symbols}<span class='tc-tabs__sep'>Timeframe:</span>{frames}</nav>"
            f"<div class='tc-live__bar'><div class='tc-live__layoutbox'><div id='tc-live-layouts{suffix}' class='tc-live__layouts' aria-label='Choose layout'></div><details class='tc-live__edit'><summary>Edit layout (single layers)</summary><div id='tc-live-layers{suffix}' class='tc-live__layers' aria-label='Show or hide lines'></div></details></div>"
            "<div class='tc-live__actions'><button type='button' class='tc-tab' data-action='now'>Go to now</button>"
            "<button type='button' class='tc-tab' data-action='fit'>Show all</button><button type='button' class='tc-tab' data-action='footprint' title='Last candles large, footprint with numbers'>Footprint</button>"
            "<span class='tc-market' role='group' aria-label='Trades behind volume profile, footprint and delta'><button type='button' class='tc-tab' data-action='market' data-market='spot' title='Volume profile, footprint, delta from spot trades'>Spot</button>"
            "<button type='button' class='tc-tab' data-action='market' data-market='perp' title='Volume profile, footprint, delta from perp trades (Binance futures)'>Perp</button></span>"
            f"<button type='button' class='tc-tab' data-action='plans'>Only TIM's trades</button><button type='button' class='tc-tab' data-action='none'>Untick all</button><button type='button' class='tc-tab' data-action='reset'>Reset lines</button>{split}</div></div>"
            f"<div class='tc-live__frame'><p id='tc-live-legend{suffix}' class='tc-live__legend'></p>"
            f"<p id='tc-live-day{suffix}' class='tc-day' hidden></p>"
            f"<div id='tc-live-overview{suffix}' class='tc-over' hidden></div>"
            f"<div id='tc-live-chart{suffix}' class='tc-live__chart' role='img' aria-label='Interactive candlestick chart'></div></div>"
            f"<p id='tc-live-status{suffix}' class='cc-note tc-live__status'>Chart loading… (needs JavaScript)</p></div>"
        )

    # Design 05.12.2026: the chart comes first (it sat 2000 px down on a laptop and further on a phone);
    # TIM's reading follows as a card, the move explanations and the long help text are folded.
    body = ("<div class='pub-title'><h1>TIM chart</h1><p>BTC, ETH, SOL, XMR, gold, Nasdaq and USDT.D on every timeframe. "
            "Zoom, pan, crosshair; every level is drawn from the moment it formed.</p></div>")
    body += (
        f"<section class='cc-section tc-live' id='tc-live' data-lang='en' data-symbol='{_safe(symbol)}' data-tf='{_safe(view)}'>"
        "<div class='tc-split' id='tc-split'>" + pane("", view) + pane("-2", second) + "</div>"
        + chart_legend("en")
        + "<details class='pub-fold pub-help'><summary>How to read and use this chart</summary>"
        "<p class='cc-note'>Mouse wheel = zoom, drag = pan, drag the price axis = change height, double-click the axis = reset. Phone: two fingers = zoom, one finger = move, drag the price axis = change height, double-tap the axis = reset. "
        "<b>BOS / MSS</b> count only on a close (a wick through the level is a sweep): BOS = break of the last swing in trend direction, "
        "MSS = close beyond the <b>Strong Low</b> (uptrend) or <b>Strong High</b> (downtrend), the low/high the last push came from. "
        "Dashed and running to now: the open Strong Low/High and the <b>BOS target</b>. Swings: 3 candles per side. "
        "Every line starts where its level formed (highs/lows at their candle, profiles at the start of their day/week) and carries "
        "timeframe and name, e.g. <b>1D VAH</b> or <b>1W POC</b>. A ← means the start lies left of the loaded candles. "
        "<b>TPO</b>: day profile from 30-minute periods (letters A, B, C … from 00:00 UTC) behind the candles, value area lighter, "
        "POC yellow, single prints orange; on timeframes up to 4h. <b>Volume profile</b> and <b>footprint</b> come from TIM's own "
        "recorded trades (BTC only): the profile per day at the day's right edge (volume per price step, value area, POC yellow, "
        "green/red tick = delta); the <b>footprint</b> (5m to 4h, “Footprint” button) follows the zoom: medium = one colour column per candle (green/red = delta, "
        "strong = high volume), close = bid × ask per price step next to a slim candle, finer steps the closer you zoom, POC framed yellow, "
        "4:1 imbalances bold (green = buyers, red = sellers), stacked imbalances (3+) as a bar at the side, unfinished auction at the high/low "
        "dotted orange, Δ and volume (V) below the candle. <b>Volume bubbles</b> (timeframes up to 4h) = large market orders from TIM's trades "
        "(all aggTrades of one taker order, same millisecond and side, from 100,000 USD): green = aggressive buyer, red = aggressive seller, "
        "circle area = order size against the largest in view, the largest carry their size in BTC; only the largest in view are shown, zooming in adds smaller ones. <b>Fibonacci</b> as in TradingView on the last big swing (wick to wick; a swing counts after a move of 3 average candle ranges against it, "
        "and while price only pulls back the fib stays on the impulse): 1 = start, 0 = end, zones 0.236 to 1 plus 0.886/0.941 and 1.618. Times in Central European time. Display only, no orders.</p>"
        "</details>"
        "<p class='tc-attrib'>Chart: <a href='https://www.tradingview.com/' rel='noopener noreferrer'>TradingView Lightweight Charts</a> (Apache 2.0).</p>"
        f"<script src='{LIB_PATH}'></script><script src='{APP_SRC}'></script></section>"
    )
    if summary:
        lead, cut, moves = summary.partition("<section class='cc-section tc-moves'")
        body += "<div id='tc-text' data-fresh>" + lead
        if cut:
            body += ("<details class='pub-fold pub-moves'><summary>Why did the price move? Recent large moves explained</summary>"
                     + cut + moves + "</details>")
        body += "</div>"
    if summary or below:
        body += "<p id='tc-text-age' class='cc-note' hidden></p>"
    return shell("Chart", "/chart", body + below, extra_css=DESK_CSS)


# --- paper journal ------------------------------------------------------------

# Journals on the public page. The three horizons come first (Uzi 27.10.2026: SHORT 15m, MID 1h,
# LONG 1D, same TIM rule); the earlier test versions stay visible below them.
HORIZONS_EN = (
    ("short", "SHORT · 15m", "Intraday: a plan at every 15-minute close, waits up to 12 h for its entry, holds up to 24 h"),
    ("mid", "MID · 1h", "Session: a plan at every hourly close, waits up to 24 h, holds up to 3 days"),
    ("long", "LONG · 1D", "Structure: a plan at every daily close, waits up to 7 days, holds up to 3 weeks"),
)
EARLIER_EN = (
    ("tim", "TIM rule 30m", "first version: fixed stop, targets at 1.5 / 2 / 3 R"),
    ("struct", "Structure rule 30m", "stop behind the 30m swing, targets at liquidity"),
    ("vp", "Volume profile rule 30m", "reaction at yesterday's value by today's context, stop behind the touch, target a naked POC"),
)
JOURNAL_KEYS = tuple(key for key, _, _ in HORIZONS_EN + EARLIER_EN)
DEFAULT_JOURNAL = "mid"
CHART_TF = {"short": "15m", "mid": "1h", "long": "1d", "tim": "30m", "struct": "30m", "level": "30m", "vp": "30m"}
ALIASES = {RULE_TIM: "tim", RULE_STRUCT: "struct", RULE_LEVEL: "level", RULE_VP: "vp"}  # older callers pass rule ids
RULES_EN = tuple((rule, name, text) for rule, (_, name, text) in zip((RULE_TIM, RULE_STRUCT, RULE_VP), EARLIER_EN))
STATUS_EN = {"OPEN": "waiting for entry", "FILLED": "in trade", "CLOSED": "closed", "INVALIDATED": "invalidated before entry",
             "REPLACED": "replaced", "EXPIRED": "expired"}
EXIT_EN = {"STOP": "stop", "BREAK_EVEN": "break-even after TP1", "BREAK_EVEN_COSTS": "break-even + costs after TP1",
           "COST_STOP": "stop at break-even + costs", "TRAIL_STOP": "trailing stop", "TP3": "TP3", "TIMEOUT": "time limit",
           "INVALIDATION": "close beyond invalidation"}
SETUP_EN = {
    "LIQUIDITY_SWEEP_REVERSAL": "a reversal after a liquidity sweep",
    "BREAKOUT_ACCEPTANCE": "a breakout that held (acceptance)",
    "FAILED_RETEST": "a failed retest",
    "FAILED_CONTINUATION": "a failed continuation",
    "REJECTION_FAILED_BREAKOUT": "a failed breakout (rejection)",
    "BALANCE_ROTATION": "a rotation inside the range",
    "EXHAUSTION_REVERSAL": "an exhaustion reversal",
    "LEVEL_REACTION": "a reaction at a main level",
    "VP_CONTEXT": "a reaction at yesterday's value (volume profile context)",
}
MARKET_EN = {"BALANCE": "range", "RANGE": "range", "TREND_UP": "uptrend", "TREND_DOWN": "downtrend", "IMBALANCE_UP": "push up",
             "IMBALANCE_DOWN": "push down"}
_ID = re.compile(r"^[0-9a-f]{6,32}$")


def _r(value: Any) -> str:
    return "–" if not isinstance(value, (int, float)) else f"{value:+.2f} R"


def _price(value: Any) -> str:
    return f"{value:,.2f}" if isinstance(value, (int, float)) else "–"


def _when(value: Any) -> str:
    moment = _time(value) if value else None
    return moment.astimezone(LOCAL).strftime("%Y-%m-%d %H:%M") if moment else "–"


JOURNAL_CSS = (
    ".pj-tabs{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin:0 0 22px}"
    ".pj-tab{display:block;padding:14px 16px;border:1px solid var(--line);border-radius:10px;background:var(--surface);color:var(--text-soft);text-decoration:none}"
    ".pj-tab:hover{border-color:var(--line-strong)}"
    ".pj-tab--active{border-color:var(--blue);background:#101b2c;color:var(--text)}"
    ".pj-tab b{display:block;font-size:15px;color:var(--text)}.pj-tab small{display:block;color:var(--muted);margin-top:2px}"
    ".pj-tab .pj-tab__num{display:block;margin-top:10px;font:700 18px var(--font-mono)}"
    ".pj-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:0 0 14px}"
    ".pj-kpi{padding:14px 16px;border:1px solid var(--line);border-radius:10px;background:var(--surface)}"
    ".pj-kpi span{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.06em}"
    ".pj-kpi strong{display:block;margin-top:6px;font:700 24px var(--font-mono);color:var(--text)}"
    ".pj-kpi small{display:block;margin-top:4px;color:var(--muted)}"
    ".pj-pos{color:var(--green)!important}.pj-neg{color:var(--red)!important}.pj-flat{color:var(--muted)!important}"
    ".pj-curve{border:1px solid var(--line);border-radius:10px;background:#0b1017;padding:12px 14px;margin:0 0 22px}"
    ".pj-curve p{margin:0 0 8px;color:var(--muted);font-size:12px}.pj-curve svg{display:block;width:100%;height:150px}"
    ".pj-now{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:10px}"
    ".pj-plan{padding:14px 16px;border:1px solid var(--line);border-left:3px solid var(--blue);border-radius:10px;background:var(--surface)}"
    ".pj-plan--short{border-left-color:var(--red)}.pj-plan--long{border-left-color:var(--green)}"
    ".pj-plan header{display:flex;justify-content:space-between;gap:8px;align-items:center;margin-bottom:8px}"
    ".pj-plan dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0;font-size:13px}.pj-plan dt{color:var(--muted)}"
    ".pj-plan dd{margin:0;font-family:var(--font-mono)}"
    ".pj-table table{min-width:640px}.pj-table td,.pj-table th{padding:10px 12px}"
    ".pj-day td{background:#0e141d;color:var(--muted);font-size:12px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;padding:7px 12px}"
    ".pj-dir{font-weight:750}.pj-dir--long{color:var(--green)}.pj-dir--short{color:var(--red)}"
    ".pj-res{display:inline-block;min-width:52px;padding:2px 8px;border-radius:5px;font-size:12px;font-weight:700;text-align:center}"
    ".pj-res--win{background:var(--green-soft);color:var(--green)}.pj-res--loss{background:var(--red-soft);color:var(--red)}"
    ".pj-res--be{background:var(--surface-soft);color:var(--muted)}"
    ".pj-more{margin-top:12px;border:1px solid var(--line);border-radius:10px;background:var(--surface)}"
    ".pj-more summary{cursor:pointer;padding:12px 16px;color:var(--text-soft);font-weight:650}"
    ".pj-more summary small{color:var(--muted);font-weight:400}.pj-more[open] summary{border-bottom:1px solid var(--line)}"
    ".pj-more__body{padding:12px 16px}.pj-more__body>p{margin:0 0 10px;color:var(--muted);font-size:13px}"
    ".pj-empty{padding:16px;border:1px dashed var(--line);border-radius:10px;color:var(--muted)}"
    ".pj-table td{white-space:nowrap}"
    "@media(max-width:640px){.pj-kpi strong{font-size:20px}.pj-tabs{grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}"
    ".pj-tab{padding:10px}.pj-tab>small:first-of-type{display:none}.pj-tab b{font-size:13px}.pj-tab .pj-tab__num{font-size:15px;margin-top:6px}"
    ".pj-trades table{min-width:0}.pj-trades .pj-wide{display:none}.pj-trades td,.pj-trades th{padding:9px 8px}}"
)
JOURNAL_STYLE = CSS + EXTRA_CSS + JOURNAL_CSS
JOURNAL_CSS += (
    ".pj-tabs--small{grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin-top:-10px}"
    ".pj-tabs--small .pj-tab{padding:9px 12px}.pj-tabs--small .pj-tab b{font-size:13px}.pj-tabs--small .pj-tab .pj-tab__num{font-size:14px;margin-top:4px}"
    ".pj-label{margin:0 0 8px;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.06em}"
    ".pj-why{white-space:normal!important;min-width:260px;color:var(--text-soft)}"
    ".pj-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px}"
    ".pj-facts dl{margin:0;padding:14px 16px;border:1px solid var(--line);border-radius:10px;background:var(--surface);"
    "display:grid;grid-template-columns:auto 1fr;gap:5px 14px;font-size:13px}"
    ".pj-facts dt{color:var(--muted)}.pj-facts dd{margin:0;font-family:var(--font-mono);text-align:right}"
    ".pj-story{font-size:17px;line-height:1.55;max-width:820px;color:var(--text)}"
    ".pj-steps{margin:0;padding:0 0 0 18px;color:var(--text-soft)}.pj-steps li{margin:4px 0}"
    "@media(max-width:640px){.pj-trades table,.pj-trades tbody{display:block;min-width:0}.pj-trades thead{display:none}"
    ".pj-trades tr{display:grid;grid-template-columns:auto auto 1fr auto;gap:6px 10px;align-items:center;border-bottom:1px solid var(--line)}"
    ".pj-trades tr td{border:0;padding:10px 12px 0}.pj-trades .pj-why{order:4;grid-column:1/-1;min-width:0;padding-top:0}"
    ".pj-trades .pj-c-res{order:2}.pj-trades .pj-c-net{order:3;text-align:right}.pj-trades .pj-c-more{order:5;grid-column:1/-1;padding:0 12px 10px}"
    ".pj-trades .pj-day td{grid-column:1/-1;padding:7px 12px}}"
)
JOURNAL_CSS += AI_TRADES_CSS + JOURNAL_ACTIVE_CSS
JOURNAL_STYLE = CSS + EXTRA_CSS + JOURNAL_CSS
NEVER_TRIGGERED = ("INVALIDATED", "REPLACED", "EXPIRED")


def journal_href(key: str) -> str:
    # Since 16.12.2026 bare /journal is the start page with the active methods; every rule journal has its own link.
    return f"/journal?rule={key}"


def journal_csp() -> str:
    """The journal pages have their own style block (no script at all), so they get their own hash."""
    style_hash = base64.b64encode(hashlib.sha256(JOURNAL_STYLE.encode()).digest()).decode()
    return (f"default-src 'none'; style-src 'sha256-{style_hash}'; script-src 'none'; connect-src 'none'; img-src 'self' data:; "
            "font-src 'none'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _tone(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "pj-flat"
    return "pj-pos" if value > 0.005 else "pj-neg" if value < -0.005 else "pj-flat"


def _closed_at(entry: Mapping[str, Any]) -> Any:
    return entry.get("closed_at") or entry.get("filled_at") or entry.get("created_at")


def _sort_key(entry: Mapping[str, Any], field: str) -> float:
    moment = _time(entry.get(field)) if entry.get(field) else None
    return moment.timestamp() if moment else 0.0


def _pct(a: Any, b: Any) -> str:
    try:
        return f"{abs(float(a) - float(b)) / float(b) * 100:.2f} %"
    except (TypeError, ValueError, ZeroDivisionError):
        return "–"


def explain(entry: Mapping[str, Any]) -> str:
    """One or two plain sentences: what TIM planned and what happened."""
    side = "Long" if entry.get("direction") == "LONG" else "Short"
    setup = SETUP_EN.get(str(entry.get("scenario_type")), "a setup from TIM's chart analysis")
    market = MARKET_EN.get(str(entry.get("market_state")), "")
    plan = (f"{side} on {setup}" + (f" in a {market}" if market else "")
            + f": entry {_price(entry.get('fill_price') or entry.get('entry'))}, stop {_price(entry.get('stop'))} "
            f"({_pct(entry.get('stop'), entry.get('entry'))} away).")
    status, reason = entry.get("status"), str(entry.get("exit_reason") or "")
    hits = len(entry.get("tp_hits") or [])
    targets = entry.get("targets") or []
    if status == "OPEN":
        return plan + " Waiting for price to reach the entry."
    if status == "FILLED":
        return plan + (f" In the trade, {hits} of 3 targets reached." if hits else " In the trade.")
    if status == "INVALIDATED":
        return plan + " Cancelled before the entry: a close beyond the invalidation level."
    if status == "REPLACED":
        return plan + " Never filled: TIM drew new levels in the same direction."
    if status == "EXPIRED":
        return plan + " Never filled: price did not come back to the entry in time."
    if reason == "STOP" and not hits:
        what = "Price went against the plan and hit the stop."
    elif reason == "TP3":
        what = "All three targets were reached."
    elif reason in ("BREAK_EVEN", "BREAK_EVEN_COSTS") or (reason in ("COST_STOP", "STOP") and hits):
        first = f" at {_price(targets[0])}" if targets else ""
        what = f"A third was taken at TP1{first}; the rest closed at break-even" + (" + costs." if reason != "BREAK_EVEN" else ".")
    elif reason == "COST_STOP":
        what = "TIM moved the stop to break-even + costs to protect the trade; price came back and closed it there."
    elif reason == "TRAIL_STOP":
        what = f"TIM trailed the stop behind the latest swing to lock in profit; it closed the rest ({hits} of 3 targets hit)."
    elif reason == "TIMEOUT":
        what = "Closed at the time limit without reaching the targets."
    elif reason == "INVALIDATION":
        what = "A close beyond the invalidation level ended the trade."
    else:
        what = "Closed."
    return f"{plan} {what}"


def _curve(trades: list[Mapping[str, Any]]) -> str:
    """Cumulative net R over the counted closed trades, oldest first, as a small inline SVG."""
    if not trades:
        return ""
    points, total = [0.0], 0.0
    for entry in trades:
        total += float(entry.get("net_r") or 0.0)
        points.append(total)
    width, height, pad = 600.0, 150.0, 12.0
    low, high = min(points + [0.0]), max(points + [0.0])
    span = (high - low) or 1.0
    step = (width - 2 * pad) / max(len(points) - 1, 1)

    def y(value: float) -> float:
        return round(pad + (high - value) / span * (height - 2 * pad), 1)

    coords = [(round(pad + i * step, 1), y(v)) for i, v in enumerate(points)]
    line = " ".join(f"{x},{yy}" for x, yy in coords)
    colour = "#35d39a" if total > 0 else "#ff6577" if total < 0 else "#8491a3"
    zero = y(0.0)
    return ("<div class='pj-curve'><p>Net result after each closed trade (R, counted trades only, oldest left)</p>"
            f"<svg viewBox='0 0 {int(width)} {int(height)}' preserveAspectRatio='none' role='img' "
            f"aria-label='Cumulative net result: {_safe(_r(total))} after {len(trades)} trades'>"
            f"<line x1='{pad}' x2='{width - pad}' y1='{zero}' y2='{zero}' stroke='#344154' stroke-dasharray='4 4' stroke-width='1'/>"
            f"<polyline points='{line}' fill='none' stroke='{colour}' stroke-width='2.5' stroke-linejoin='round' vector-effect='non-scaling-stroke'/>"
            f"<circle cx='{coords[-1][0]}' cy='{coords[-1][1]}' r='4' fill='{colour}'/></svg></div>")


def _tab(key: str, name: str, text: str, journal: Mapping[str, Any] | None, active: bool, small: bool = False) -> str:
    stats = summary(journal or {})
    if stats["closed"]:
        number = (f"<span class='pj-tab__num {_tone(stats['sum_net_r'])}'>{_safe(_r(stats['sum_net_r']))}</span>"
                  f"<small>{stats['closed']} closed trade{'s' if stats['closed'] != 1 else ''}</small>")
    else:
        number = ("<span class='pj-tab__num pj-flat'>–</span><small>"
                  + ("no closed trade yet" if (journal or {}).get("entries") else "no plan yet") + "</small>")
    current = " aria-current='page'" if active else ""
    return (f"<a class='pj-tab{' pj-tab--active' if active else ''}' href='{journal_href(key)}'{current}>"
            f"<b>{_safe(name)}</b>" + ("" if small else f"<small>{_safe(text)}</small>") + f"{number}</a>")


def _kpis(stats: Mapping[str, Any], waiting: int, in_trade: int) -> str:
    closed = stats["closed"]
    net = stats["sum_net_r"] if closed else None
    per = stats["sum_net_r"] / closed if closed else None
    rate = f"{stats['net_wins'] / closed * 100:.0f} %" if closed else "–"
    tiles = (
        ("Net result", f"<strong class='{_tone(net)}'>{_safe(_r(net))}</strong>", "after fees and slippage"),
        ("Closed trades", f"<strong>{closed}</strong>", f"{stats['net_wins']} won · {closed - stats['net_wins']} lost or flat" if closed else "none yet"),
        ("Win rate", f"<strong>{_safe(rate)}</strong>", "share of trades with net R above 0"),
        ("Per trade", f"<strong class='{_tone(per)}'>{_safe(_r(per))}</strong>", "average net R"),
        ("Open now" if paper_pause.since() is None else "Open when the pause began", f"<strong>{waiting + in_trade}</strong>", f"{in_trade} in trade · {waiting} waiting for entry"),
    )
    return "<div class='pj-kpis'>" + "".join(
        f"<div class='pj-kpi'><span>{label}</span>{value}<small>{_safe(note)}</small></div>" for label, value, note in tiles) + "</div>"


def _direction(entry: Mapping[str, Any]) -> str:
    direction = str(entry.get("direction") or "–")
    return f"<span class='pj-dir pj-dir--{_safe(direction.lower())}'>{_safe(direction)}</span>"


def _targets(entry: Mapping[str, Any]) -> str:
    return " · ".join(f"{_price(t)}" for t in entry.get("targets") or [] if t is not None) or "–"


def _detail_href(key: str, entry: Mapping[str, Any]) -> str:
    return f"/journal/trade?rule={key}&amp;id={_safe(str(entry.get('id') or ''))}"


def _now_card(key: str, entry: Mapping[str, Any]) -> str:
    direction = str(entry.get("direction") or "").lower()
    state = "in trade" if entry.get("status") == FILLED else "waiting for entry"
    if paper_pause.since() is not None:
        state = f"paused, was {state}; not settled yet"
    since = entry.get("filled_at") if entry.get("status") == FILLED else entry.get("created_at")
    return (f"<article class='pj-plan pj-plan--{_safe(direction)}'><header>{_direction(entry)}<span class='cc-note'>{_safe(state)}</span></header>"
            f"<p class='cc-note'>{_safe(explain(entry))}</p>"
            f"<dl><dt>Since</dt><dd>{_safe(_when(since))}</dd><dt>Entry</dt><dd>{_safe(_price(entry.get('entry')))}</dd>"
            f"<dt>Stop</dt><dd>{_safe(_price(entry.get('stop')))}</dd><dt>Targets</dt><dd>{_safe(_targets(entry))}</dd></dl>"
            f"<p class='cc-note'><a href='{_detail_href(key, entry)}'>Details</a></p></article>")


def _result(net: Any) -> str:
    if not isinstance(net, (int, float)):
        return "<span class='pj-res pj-res--be'>–</span>"
    kind, word = ("win", "Win") if net > 0.005 else ("loss", "Loss") if net < -0.005 else ("be", "Flat")
    return f"<span class='pj-res pj-res--{kind}'>{word}</span>"


def _exit(entry: Mapping[str, Any]) -> str:
    reason = entry.get("exit_reason")
    return EXIT_EN.get(str(reason), str(reason).lower()) if reason else "–"


def _trade_rows(key: str, trades: list[Mapping[str, Any]]) -> str:
    rows, day = [], None
    for entry in trades:
        moment = _time(_closed_at(entry))
        label = moment.astimezone(LOCAL).strftime("%a %d %b %Y") if moment else "–"
        if label != day:
            day = label
            rows.append(f"<tr class='pj-day'><td colspan='6'>{_safe(label)}</td></tr>")
        rows.append(
            f"<tr><td>{_safe(moment.astimezone(LOCAL).strftime('%H:%M') if moment else '–')}</td><td>{_direction(entry)}</td>"
            f"<td class='pj-why'>{_safe(explain(entry))}</td><td class='pj-c-res'>{_result(entry.get('net_r'))}</td>"
            f"<td class='mono pj-c-net {_tone(entry.get('net_r'))}'>{_safe(_r(entry.get('net_r')))}</td>"
            f"<td class='pj-c-more'><a href='{_detail_href(key, entry)}'>Details</a></td></tr>")
    return "".join(rows)


def _table(head: tuple[str, ...], rows: str, kind: str = "", wide: tuple[str, ...] = ()) -> str:
    cells = "".join(f"<th class='pj-wide'>{h}</th>" if h in wide else f"<th>{h}</th>" for h in head)
    return (f"<div class='table-wrap pj-table {kind}'><table><thead><tr>" + cells
            + f"</tr></thead><tbody>{rows}</tbody></table></div>")


def _more(title: str, note: str, body: str, count: int) -> str:
    return (f"<details class='pj-more'><summary>{_safe(title)} <small>({count})</small></summary>"
            f"<div class='pj-more__body'><p>{_safe(note)}</p>{body}</div></details>")


def _normal(journals: Mapping[str, Mapping[str, Any]], shown: str) -> tuple[dict[str, Mapping[str, Any]], str]:
    keyed = {ALIASES.get(key, key): value for key, value in journals.items()}
    shown = ALIASES.get(shown, shown)
    if shown not in JOURNAL_KEYS:
        shown = DEFAULT_JOURNAL if DEFAULT_JOURNAL in keyed or not keyed else next(iter(keyed))
    return keyed, shown


def _archive(journals: Mapping[str, Mapping[str, Any]], shown: str | None = None) -> str:
    """The old rule journals (Uzi 16.12.2026: no longer active methods). Some still write plans in the background."""
    tabs = "".join(_tab(key, name, text, journals.get(key), key == shown, small=True) for key, name, text in HORIZONS_EN + EARLIER_EN
                   if key in journals or key == shown)
    if not tabs:
        return ""
    return ("<section class='cc-section ja-archive' id='earlier'><div class='cc-section__head'><div>"
            "<p class='cc-section__eyebrow'>3 · Earlier</p><h2>Earlier strategies</h2><p class='cc-section__note'>TIM's first "
            "rule-based plans (15 minutes, 1 hour, 1 day and three 30-minute versions). Each has its own journal with all its "
            "paper trades: tap one to open it. They are not part of TIM's active tests any more; "
            + ("some still write plans in the background so that nothing is lost." if paper_pause.since() is None else "during the pause they write no plans.")
            + " On the chart: the \"Old rule plans\" tick boxes.</p></div></div>"
            f"<nav class='pj-tabs pj-tabs--small' aria-label='Earlier strategies'>{tabs}</nav></section>")


def journal_page(journals: Mapping[str, Mapping[str, Any]], shown: str | None = None,
                 ai: tuple[Mapping[str, Any] | None, Mapping[str, Any] | None] | None = None,
                 active: Mapping[str, Any] | None = None) -> str:
    """Start page (``active`` given, no known ``shown``): the methods TIM tests right now, their open trades and
    finished trades, the old rule journals folded into an archive (Uzi 16.12.2026). With a known ``shown`` (or without
    ``active``): one rule journal with headline numbers, result curve, open plans and closed trades.
    ``ai`` = (Lagebild state, KI-Gehirn state), the older way to hand over the AI trades."""
    if active is None and ai is not None:
        active = {"lagebild": ai[0], "gehirn": ai[1]}
    if active is not None and shown in METHOD_KEYS:  # one strategy's own journal (Uzi 16.12.2026)
        title = next(t for k, t, _ in METHODS if k == shown)
        body = _hero(f"Journal · {title}", "All trades of this one strategy, on paper. No real money, no orders.")
        return shell(f"Journal · {title}", "/journal", body + pause_banner() + method_body(shown, active), extra_css=JOURNAL_CSS)
    if active is not None and shown in journal_more.KEYS and isinstance(active.get("more"), Mapping) and shown in active["more"]:  # Uzi 17.12.2026
        title = next(s[1] for s in journal_more.SYSTEMS if s[0] == shown)
        body = _hero(f"Journal · {title}", "All paper trades of this one system. No real money, no orders.")
        return shell(f"Journal · {title}", "/journal", body + pause_banner() + journal_more.body(shown, active.get("more")), extra_css=JOURNAL_CSS)
    known = ALIASES.get(shown, shown) in JOURNAL_KEYS if shown else False
    if active is not None and not known:
        keyed, _ = _normal(journals, DEFAULT_JOURNAL)
        body = _hero("Paper journal", "TIM's paper trades: the methods in the test first, older methods in the archive.")
        return shell("Paper journal", "/journal", body + active_page_body(active, _archive(keyed)), extra_css=JOURNAL_CSS)
    journals, shown = _normal(journals, shown or DEFAULT_JOURNAL)
    horizon_tabs = "".join(_tab(key, name, text, journals.get(key), key == shown) for key, name, text in HORIZONS_EN
                           if key in journals or key == shown)
    earlier_tabs = "".join(_tab(key, name, text, journals.get(key), key == shown, small=True) for key, name, text in EARLIER_EN
                           if key in journals)
    journal = journals.get(shown) or {}
    name, rule_text = next(((n, t) for k, n, t in HORIZONS_EN + EARLIER_EN if k == shown), ("", ""))
    body = _hero("Paper journal", "TIM writes down long and short plans by itself and follows each one on 1-minute candles, "
                 "in three timeframes. Paper only, no orders. 1 R = distance from entry to stop; net = after 0.05 % fees and "
                 "0.03 % slippage per side.") + pause_banner()
    if active is not None:  # a rule journal opened from the archive
        body += ("<p class='ja-banner'><b>Archive.</b> This is an older rule-based method, no longer one of TIM's active "
                 "tests. <a href='/journal'>← Back to the active methods</a></p>")
    if horizon_tabs:
        body += f"<p class='pj-label'>Timeframes</p><nav class='pj-tabs' aria-label='Timeframe'>{horizon_tabs}</nav>"
    if earlier_tabs:
        body += f"<p class='pj-label'>Earlier test versions (30m)</p><nav class='pj-tabs pj-tabs--small' aria-label='Earlier versions'>{earlier_tabs}</nav>"

    if str(journal.get("integrity") or "").startswith("LOG_BROKEN"):
        body += "<section class='cc-section'><p class='pj-empty'>Journal locked: the event log needs a check.</p></section>"
        return shell("Paper journal", "/journal", body, extra_css=JOURNAL_CSS)

    every = list(journal.get("entries") or [])
    counted = [e for e in every if not e.get("excluded")]
    excluded = [e for e in every if e.get("excluded")]
    trades = sorted((e for e in counted if e.get("status") == "CLOSED" and e.get("gross_r") is not None),
                    key=lambda e: _sort_key(e, "closed_at") or _sort_key(e, "created_at"))
    now = sorted((e for e in counted if e.get("status") in (OPEN, FILLED)), key=lambda e: _sort_key(e, "created_at"), reverse=True)
    never = sorted((e for e in counted if e.get("status") in NEVER_TRIGGERED), key=lambda e: _sort_key(e, "created_at"), reverse=True)
    stats = summary(journal)
    in_trade = sum(e.get("status") == FILLED for e in now)

    body += (f"<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>{_safe(name)}</p>"
             f"<h2>Result so far</h2><p class='cc-section__note'>{_safe(rule_text)}. Few closed trades say little; "
             "the numbers only mean something after many. "
             f"<a href='/chart?tf={CHART_TF[shown]}'>See the plans on the chart</a>.</p></div></div>"
             f"{_kpis(stats, len(now) - in_trade, in_trade)}{_curve(trades)}</section>")

    cards = "".join(_now_card(shown, e) for e in now) or "<p class='pj-empty'>No open plan right now.</p>"
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Now</p>"
             f"<h2>Open plans</h2></div></div><div class='pj-now'>{cards}</div></section>")

    latest = list(reversed(trades))[:100]
    empty = "No plans yet." if not every else "No closed trade yet."
    trade_table = (_table(("Closed", "Side", "What happened", "Result", "Net R", ""), _trade_rows(shown, latest), "pj-trades")
                   if latest else f"<p class='pj-empty'>{empty}</p>")
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Trades</p>"
             f"<h2>Closed trades{' (latest 100)' if len(trades) > 100 else ''}</h2>"
             "<p class='cc-section__note'>Newest first, Central European time. Details shows every number of a trade.</p></div></div>"
             f"{trade_table}")
    if never:
        rows = "".join(_plan_row(e, shown) for e in never[:100])
        body += _more("Plans that never triggered", "Written down, but price never reached the entry, a newer plan replaced it, "
                      "or it ran out of time. They cost nothing and are not counted.", _plan_table(rows), len(never))
    if excluded:
        rows = "".join(_plan_row(e, shown) for e in sorted(excluded, key=lambda e: _sort_key(e, "created_at"), reverse=True)[:100])
        body += _more("Corrected entries, not counted", "Booking errors found in review (plans recorded after their stop had "
                      "already been hit, one double booking). They stay listed for transparency but are left out of every number.",
                      _plan_table(rows), len(excluded))
    body += "</section>"

    rows = []
    for key, rname, _ in HORIZONS_EN + EARLIER_EN:
        other = journals.get(key)
        if other is None:
            continue
        s = summary(other)
        rate = f"{s['win_rate'] * 100:.0f} %" if s["win_rate"] is not None else "–"
        per = s["sum_net_r"] / s["closed"] if s["closed"] else None
        rows.append(f"<tr><td><a href='{journal_href(key)}'>{_safe(rname)}</a></td><td>{s['plans']}</td><td>{s['closed']}</td>"
                    f"<td>{_safe(rate)}</td><td class='mono {_tone(s['sum_net_r'] if s['closed'] else None)}'>{_safe(_r(s['sum_net_r'] if s['closed'] else None))}</td>"
                    f"<td class='mono'>{_safe(_r(per))}</td><td class='mono'>{_safe(_r(s['sum_r'] if s['closed'] else None))}</td>"
                    f"<td>{s['excluded']['plans']}</td></tr>")
    body += ("<section class='cc-section'>" + _more(
        "Compare all journals", "Same market, same candles, different timeframes and rules. Win rate here counts gross R above 0.",
        _table(("Journal", "Plans", "Closed", "Win rate", "Net sum", "Net per trade", "Gross sum", "Not counted"), "".join(rows)), len(rows))
        + f"<p class='cc-note'>Raw data as JSON: <a href='/api/plan-journal?rule={shown}'>{_safe(name)}</a>.</p></section>")
    return shell("Paper journal", "/journal", body, extra_css=JOURNAL_CSS)


def _plan_table(rows: str) -> str:
    return _table(("Created", "Plan", "Entry", "Stop", "Targets", "Status", "Net R", ""), rows)


def _plan_row(entry: Mapping[str, Any], key: str = DEFAULT_JOURNAL) -> str:
    status = STATUS_EN.get(str(entry.get("status")), str(entry.get("status") or "–").lower())
    if entry.get("exit_reason"):
        status += f" ({EXIT_EN.get(str(entry['exit_reason']), str(entry['exit_reason']).lower())})"
    if entry.get("excluded"):
        status = "not counted (corrected) · " + status
    targets = " · ".join(f"TP{i} {_price(t)}" for i, t in enumerate(entry.get("targets") or [], start=1) if t is not None) or "–"
    return (f"<tr><td>{_safe(_when(entry.get('created_at')))}</td><td>{_direction(entry)}</td>"
            f"<td class='mono'>{_safe(_price(entry.get('entry')))}</td><td class='mono'>{_safe(_price(entry.get('stop')))}</td>"
            f"<td>{_safe(targets)}</td><td>{_safe(status)}</td>"
            f"<td class='mono'>{_safe(_r(entry.get('net_r')))}</td><td><a href='{_detail_href(key, entry)}'>Details</a></td></tr>")


# --- one trade -----------------------------------------------------------------

def _steps(entry: Mapping[str, Any]) -> list[tuple[Any, str]]:
    """What happened, in time order."""
    steps: list[tuple[Any, str]] = [(entry.get("created_at"), f"Plan written at the {entry.get('timeframe') or ''} close.")]
    if entry.get("armed_at"):
        steps.append((entry["armed_at"], "Price broke through the entry first; the limit waited for the retest."))
    if entry.get("filled_at"):
        steps.append((entry["filled_at"], f"Filled at {_price(entry.get('fill_price') or entry.get('entry'))}."))
    for index, moment in enumerate(entry.get("tp_hits") or [], start=1):
        target = (entry.get("targets") or [None] * 3)[index - 1] if index <= len(entry.get("targets") or []) else None
        steps.append((moment, f"TP{index} reached ({_price(target)}): a third taken."))
    if entry.get("tim_verdict_at") and entry.get("tim_verdict"):
        verdict = "protect the trade" if entry["tim_verdict"] == "SICHERN" else "hold"
        steps.append((entry["tim_verdict_at"], f"TIM judged the running trade: {verdict}."))
    moves = entry.get("stop_path") or ([[entry["cost_stop_at"], entry["cost_stop"], entry.get("cost_stop_kind")]]
                                       if entry.get("cost_stop_at") and entry.get("cost_stop") is not None else [])
    for at, price, kind in moves:
        where = "behind the latest swing" if str(kind).upper() == "SWING" else "to break-even + costs"
        steps.append((at, f"Stop moved {where}: {_price(price)}."))
    review = entry.get("stop_review") or {}
    if review.get("checked_through"):
        steps.append((review["checked_through"], "The stop was only a wick: price closed back beyond it right after." if review.get("wick")
                      else "Not a wick: price stayed beyond the stop after it was hit."))
    if entry.get("closed_at"):
        end = STATUS_EN.get(str(entry.get("status")), "closed")
        if entry.get("status") == "CLOSED":
            end = f"Closed ({_exit(entry)}) at {_price(entry.get('exit_price'))}: {_r(entry.get('net_r'))} net."
        steps.append((entry["closed_at"], end[:1].upper() + end[1:]))
    return sorted(steps, key=lambda item: _sort_key({"t": item[0]}, "t"))


def _facts(title: str, pairs: list[tuple[str, str]]) -> str:
    return f"<dl aria-label='{_safe(title)}'>" + "".join(f"<dt>{_safe(k)}</dt><dd>{_safe(v)}</dd>" for k, v in pairs) + "</dl>"


def trade_page(journals: Mapping[str, Mapping[str, Any]], key: str, trade_id: str) -> str | None:
    """Every number of one plan. None when the journal or the id is unknown."""
    journals, key = _normal(journals, key)
    if not _ID.match(trade_id or ""):
        return None
    entry = next((e for e in (journals.get(key) or {}).get("entries") or [] if e.get("id") == trade_id), None)
    if entry is None:
        return None
    name = next((n for k, n, _ in HORIZONS_EN + EARLIER_EN if k == key), key)
    side = "Long" if entry.get("direction") == "LONG" else "Short"
    status = STATUS_EN.get(str(entry.get("status")), str(entry.get("status") or "").lower())
    if entry.get("status") in (OPEN, FILLED) and paper_pause.since() is not None:
        status = f"paused, was {status}; not settled yet"
    head = f"{side} · {name} · {status}" + (f" · {_r(entry.get('net_r'))}" if entry.get("net_r") is not None else "")
    targets = entry.get("targets") or []
    plan = [("Created", _when(entry.get("created_at"))), ("Entry", _price(entry.get("entry"))),
            ("Entry zone", f"{_price(entry.get('entry_low'))} – {_price(entry.get('entry_high'))}"),
            ("Stop", f"{_price(entry.get('stop'))} ({_pct(entry.get('stop'), entry.get('entry'))})"),
            *[(f"TP{i}", _price(t)) for i, t in enumerate(targets, start=1)],
            ("Invalidation", f"close {entry.get('invalidation_side') or ''} {_price(entry.get('invalidation_level'))}")]
    result = [("Filled", _when(entry.get("filled_at"))), ("Fill price", _price(entry.get("fill_price"))),
              ("Closed", _when(entry.get("closed_at"))), ("Exit", f"{_exit(entry)} at {_price(entry.get('exit_price'))}"),
              ("Gross", _r(entry.get("gross_r"))), ("Fees", _r(-(entry.get("fee_r") or 0)) if entry.get("fee_r") is not None else "–"),
              ("Slippage", _r(-(entry.get("slippage_r") or 0)) if entry.get("slippage_r") is not None else "–"),
              ("Net", _r(entry.get("net_r"))), ("Best during trade", _r(entry.get("max_favorable_r"))),
              ("Worst during trade", _r(entry.get("max_adverse_r")))]
    context = [("Timeframe", str(entry.get("timeframe") or "–")),
               ("Setup", SETUP_EN.get(str(entry.get("scenario_type")), str(entry.get("scenario_type") or "–")).removeprefix("a ").removeprefix("an ")),
               ("Market", MARKET_EN.get(str(entry.get("market_state")), str(entry.get("market_state") or "–")).lower()),
               ("Setup grade", f"{entry.get('setup_grade') or '–'} (heuristic)"), ("Data quality", str(entry.get("data_quality") or "–").lower()),
               ("Counted", "no, corrected" if entry.get("excluded") else "yes"), ("Id", str(entry.get("id")))]
    steps = "".join(f"<li><span class='mono'>{_safe(_when(moment))}</span> {_safe(text)}</li>" for moment, text in _steps(entry))
    body = _hero(head, "One plan from TIM's paper journal. Paper only, no orders.") + pause_banner()
    body += (f"<section class='cc-section'><p class='pj-story'>{_safe(explain(entry))}</p>"
             f"<p class='cc-note'><a href='{journal_href(key)}'>← back to {_safe(name)}</a> · "
             f"<a href='/chart?tf={CHART_TF.get(key, '30m')}'>see it on the chart</a></p></section>")
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Numbers</p><h2>Key data</h2></div></div>"
             f"<div class='pj-facts'>{_facts('Plan', plan)}{_facts('Result', result)}{_facts('Context', context)}</div></section>")
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Timeline</p><h2>What happened</h2>"
             "<p class='cc-section__note'>Central European time.</p></div></div>"
             f"<ol class='pj-steps'>{steps}</ol></section>")
    return shell("Paper trade", "/journal", body, extra_css=JOURNAL_CSS)


# --- live account ------------------------------------------------------------

LIVE_DISCLAIMER = ("Research, not financial advice. This page shows TIM's one small real-money test account; "
                   "it is not a recommendation and not an offer. Values come from the exchange every few minutes and can be delayed.")
LIVE_STALE_MINUTES = 20


def _usd(value: Any) -> str:
    return f"{value:,.2f} $" if isinstance(value, (int, float)) else "–"


# Which paper journals the live trader may open trades from (Uzi 03.11.2026: only MID 1h). The status file may
# name them in "entry_timeframes" (or "timeframes"); without that field the page shows the current setting.
LIVE_TIMEFRAMES = ("1h",)
LIVE_JOURNAL_LINK = {"15m": "/journal?rule=short", "1h": "/journal?rule=mid", "1d": "/journal?rule=long"}


def _live_timeframes(status: Mapping[str, Any] | None) -> tuple[str, ...]:
    tfs = None
    if isinstance(status, Mapping):
        tfs = status.get("entry_timeframes", status.get("timeframes"))
    if isinstance(tfs, (list, tuple)):
        picked = tuple(tf for tf in LIVE_JOURNAL_LINK if tf in tfs)
        if picked:
            return picked
    return LIVE_TIMEFRAMES


READING_CSS = (
    ".rd-bar{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}"
    ".rd-bar a{padding:6px 12px;border:1px solid var(--line);border-radius:8px;color:var(--text-soft);text-decoration:none}"
    ".rd-bar a[aria-current]{border-color:var(--blue);color:var(--text);background:#101b2c}"
    ".rd-chart{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:#0b0f17}"
    ".rd-svg{display:block;width:100%;height:auto}"
    ".rd-list{margin:14px 0 0;padding:0;list-style:none;display:grid;gap:8px}"
    ".rd-item{padding:10px 12px;border:1px solid var(--line);border-left-width:4px;border-radius:8px;background:var(--surface);line-height:1.45}"
    ".rd-buy{border-left-color:#5b8cff}.rd-sell{border-left-color:#ff6b6b}.rd-warn{border-left-color:#ffc53d}"
    ".rd-flat{border-left-color:#9aa4b2}.rd-level{border-left-color:#3ddc97}"
    ".rd-now{margin:12px 0 4px;font-size:1.05rem}.rd-stamp{color:var(--text-soft);font-size:.9rem}"
)
READING_STYLE = CSS + EXTRA_CSS + READING_CSS
READING_DISCLAIMER = ("Not financial advice / Keine Anlageberatung. TIM describes what the chart already shows; "
                      "no signal, no recommendation, no orders.")


def reading_csp() -> str:
    """The reading page is the live chart (same scripts and data as /chart) plus its own style block."""
    import re

    from src.dashboard.pages.chart import CHART_CSP

    style_hash = base64.b64encode(hashlib.sha256(READING_STYLE.encode()).digest()).decode()
    return re.sub(r"style-src '[^']*'", f"style-src 'sha256-{style_hash}'", CHART_CSP, count=1)


def reading_page(card: str, timeframe: str, lang: str) -> str:
    """TIM chart reading (BTC) for logged-in traders, in English or German (Uzi 23.11.2026)."""
    de = lang == "de"
    title = "TIM Chart-Deutung" if de else "TIM chart reading"
    intro = ("TIM liest den BTC-Chart automatisch und schreibt die wichtigsten Stellen als Kästen direkt in den Chart. "
             "Darunter dasselbe als Text." if de else
             "TIM reads the BTC chart automatically and writes the key spots as boxes straight onto the chart. The same as text below.")

    def link(lg: str, label: str, current: bool) -> str:
        return f"<a href='/reading?tf={timeframe}&amp;lang={lg}'" + (" aria-current='page'" if current else "") + f">{_safe(label)}</a>"

    # Uzi 23.11.2026 ("wie ein Chart-Layout"): the real interactive chart, opened on the "TIM AI overlay" layout, so the
    # boxes sit on the live candles. Own browser memory (data-space), so choices here never change /chart.
    # One chart, one reading (Uzi 24.11.2026): no timeframe tabs here; the reading is the same on every timeframe.
    frames = "<span class='tc-tabs__sep'>" + ("BTC 30m · großes Bild aus 4h" if de else "BTC 30m · big picture from 4h") + "</span>"
    now_label, fit_label = ("Zu jetzt", "Alles zeigen") if de else ("Go to now", "Show all")
    layers_label = "Ebenen einzeln" if de else "Single layers"
    chart = (
        f"<section class='cc-section tc-live' id='tc-live' data-lang='{'de' if de else 'en'}' data-symbol='BTCUSDT' data-tf='{_safe(timeframe)}'"
        " data-layout='tim:ai' data-fp='delta' data-space='reading'><div class='tc-pane' id='tc-pane'>"
        f"<nav class='tc-tabs' aria-label='Timeframe'>{frames}</nav>"
        "<div class='tc-live__bar'><div class='tc-live__layoutbox'><div id='tc-live-layouts' class='tc-live__layouts'></div>"
        f"<details class='tc-live__edit'><summary>{layers_label}</summary><div id='tc-live-layers' class='tc-live__layers'></div></details></div>"
        f"<div class='tc-live__actions'><button type='button' class='tc-tab' data-action='now'>{now_label}</button>"
        f"<button type='button' class='tc-tab' data-action='fit'>{fit_label}</button></div></div>"
        "<div class='tc-live__frame'><p id='tc-live-legend' class='tc-live__legend'></p>"
        "<div id='tc-live-chart' class='tc-live__chart' role='img' aria-label='TIM AI overlay chart'></div></div>"
        f"<p id='tc-live-status' class='cc-note tc-live__status'>{'Chart lädt …' if de else 'Chart loading…'}</p></div>"
        f"<script src='{LIB_PATH}'></script><script src='{APP_SRC}'></script></section>")
    bar = "<div class='rd-bar'>" + link("en", "English", not de) + link("de", "Deutsch", de) + "</div>"
    body = _hero(title, intro) + f"<section class='cc-section'>{bar}</section>" + chart + f"<section class='cc-section'>{card}</section>"
    return shell(title, "/reading", body, extra_css=READING_CSS, disclaimer=READING_DISCLAIMER)


# --- market read (/desk) -------------------------------------------------------
# Uzi 16.12.2026: one page with everything a good read of price, auction and flow needs, and TIM's live reading
# at the end. The numbers come from ``market_desk`` (computed by the server every few minutes, not per click).
DESK_CSS = READING_CSS + (
    ".dk-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px 18px;margin:0 0 10px}"
    ".dk-head h1{margin:0;font-size:1.5rem}.dk-px{font-family:var(--font-mono);font-size:1.4rem;font-weight:700}"
    ".dk-stamp{color:var(--text-soft);font-size:.88rem}"
    ".dk-read{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin:0 0 14px}"
    ".dk-card{padding:12px 14px;border:1px solid var(--line);border-top-width:3px;border-radius:10px;background:var(--surface);line-height:1.45}"
    ".dk-card h2{margin:0 0 6px;font-size:.82rem;letter-spacing:.08em;text-transform:uppercase}"
    ".dk-card p{margin:0}.dk-a{border-top-color:#f5a524}.dk-a h2{color:#f5a524}.dk-f{border-top-color:#22d3ee}.dk-f h2{color:#22d3ee}"
    ".dk-p{border-top-color:#c084fc}.dk-p h2{color:#c084fc}.dk-long{border-top-color:#2fbf71}.dk-long h2{color:#2fbf71}"
    ".dk-short{border-top-color:#e5484d}.dk-short h2{color:#e5484d}"
    ".dk-note{color:var(--text-soft);font-size:.86rem;margin:4px 0 14px}"
    ".dk-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin:14px 0}"
    ".dk-topic{display:flex;flex-direction:column;gap:10px;min-width:0;padding:14px;border:1px solid var(--line);border-top-width:3px;border-radius:12px;background:var(--surface)}"
    ".dk-cols{align-items:start}.dk-topic h2{display:flex;justify-content:space-between;align-items:center;margin:0;font-size:1.1rem}.dk-topic p{margin:0;line-height:1.5}"
    ".dk-topic.dk-a{border-top-color:#f5a524}.dk-topic.dk-f{border-top-color:#22d3ee}.dk-topic.dk-p{border-top-color:#c084fc}"
    ".dk-more>summary{cursor:pointer;padding:9px 2px;color:var(--text-soft);font-weight:600}.dk-more>.dk-box{margin-top:10px}"
    ".dk-here td{color:#ffc53d;font-weight:700;border-top:1px solid #ffc53d;border-bottom-color:#ffc53d}.dk-marks td:last-child{white-space:nowrap}"
    ".dk-under{margin-top:18px}.dk-under .dk-head{align-items:center}"
    ".dk-box{padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:#0b0f17;min-width:0;overflow:hidden}"
    ".dk-box h3{margin:0 0 6px;font-size:.86rem;color:var(--text-soft);font-weight:600}"
    ".dk-ladder,.dk-spark{display:block;width:100%;height:auto}.dk-spark{height:70px}"
    ".dk-ends{display:flex;justify-content:space-between;font-family:var(--font-mono);font-size:.78rem;color:var(--text-soft)}"
    ".dk-grid{stroke:#1d2430}.dk-ax{fill:#8b96a8;font-size:11px}.dk-zero{stroke:#3a4352;stroke-dasharray:3 4}"
    ".dk-day{fill:rgba(154,164,178,.16);stroke:#9aa4b2;stroke-opacity:.6}.dk-day--range{fill:rgba(245,165,36,.18);stroke:#f5a524}"
    ".dk-day--now{fill:rgba(76,141,255,.18);stroke:#4c8dff}.dk-poc{stroke:#e6edf3;stroke-width:2.4}"
    ".dk-link{stroke:#e6edf3;stroke-opacity:.45;stroke-dasharray:4 3}.dk-range{fill:rgba(245,165,36,.07)}"
    ".dk-rangemid{stroke:#f5a524;stroke-dasharray:8 5;stroke-width:1.6}.dk-thin{fill:rgba(76,141,255,.12)}"
    ".dk-vol{fill:#6e7b8c;opacity:.8}.dk-vol--thin{fill:#4c8dff;opacity:.95}.dk-price{stroke:#ffc53d;stroke-width:1.4}"
    ".dk-pricetext{fill:#ffc53d;font-size:11px;font-weight:700}"
    ".dk-table{display:table;width:100%;min-width:0;table-layout:auto;border-collapse:collapse;font-size:.86rem}.dk-table td,.dk-table th{padding:3px 6px;border-bottom:1px solid #1d2430;text-align:left}"
    ".dk-table th{color:var(--text-soft);font-weight:600}.dk-num{font-family:var(--font-mono);text-align:right}"
    ".dk-tag{display:inline-block;padding:1px 7px;border-radius:999px;font-size:.76rem;border:1px solid var(--line)}"
    ".dk-tag--warn{border-color:#ffc53d;color:#ffc53d}.dk-tag--up{border-color:#2fbf71;color:#2fbf71}.dk-tag--down{border-color:#e5484d;color:#e5484d}"
    ".dk-none{color:var(--text-soft);margin:0}"
    ".dk-legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:.78rem;color:var(--text-soft);margin:6px 0 0}"
    ".dk-now{margin:0 0 14px;padding:14px 16px;border:1px solid var(--line);border-left-width:6px;border-radius:12px;background:var(--surface)}"
    ".dk-now--short{border-left-color:#e5484d}.dk-now--long{border-left-color:#2fbf71}.dk-now--neutral{border-left-color:#9aa4b2}"
    ".dk-now h2{margin:0 0 8px;font-size:1.25rem}.dk-now--short h2{color:#ff6b6b}.dk-now--long h2{color:#3ddc97}"
    ".dk-now dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:0;font-size:.95rem;line-height:1.4}"
    ".dk-untested{margin:0 0 10px;padding:8px 11px;border-left:4px solid #ffc53d;background:rgba(255,197,61,.08);border-radius:6px;font-size:.92rem;font-weight:600;color:#ffc53d}"
    ".dk-now dt{color:var(--text-soft);font-weight:600}.dk-now dd{margin:0}.dk-now .dk-why{color:var(--text-soft);margin:0 0 8px}"
    "@media (max-width:560px){.dk-now dl{grid-template-columns:1fr}.dk-now dd{margin-bottom:6px}}"
    ".dk-key{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:6px 16px;list-style:none;padding:10px 12px;"
    "margin:8px 0 0;border:1px solid var(--line);border-radius:10px;background:#0b0f17;font-size:.84rem;line-height:1.35}"
    ".dk-key li{display:flex;gap:8px;align-items:flex-start}.dk-key b{color:var(--text)}"
    ".dk-sw{flex:0 0 22px;height:0;margin-top:.6em;border-top:2px solid #c3cad6}.dk-sw--box{height:10px;margin-top:.25em;border:0}"
    ".dk-sw--vp{background:rgba(76,141,255,.42)}.dk-sw--poc{border-top:4px solid #f5c542}.dk-sw--naked{border-top:2px dashed #f5c542}"
    ".dk-sw--trig{border-top:2px solid #e8ecf3}.dk-sw--tgt{border-top:2px dashed #ef5350;position:relative}"
    ".dk-sw--val{border-top:2px dashed #4c8dff}.dk-sw--rng{border-top:2px solid #ff9f43}.dk-sw--wall{border-top:2px dashed #3ddc97}"
    ".dk-sw--mon{border-top:2px solid #3ddc97}.dk-sw--wk{border-top:2px dashed #9aa4b2}.dk-sw--imb{border-top:2px dotted #ef5350}"
    ".dk-sw--abs{border-top:2px dashed #e8ecf3}.dk-sw--sess{border-top:2px dashed #f5c542}"
    ".dk-sw--pdh{border-top:2px solid #56c8f5}.dk-sw--ema{border-top:3px solid #c792ea}.dk-sw--ote{border-top:2px dotted #ffb86b}"
    ".dk-sw--hvn{border-top:4px solid #7db4ff}"
    ".dk-sw--mopen{border-top:2px dashed #a3be8c}.dk-dim{color:var(--muted,#8b95a5);font-size:.9em}"
    ".dk-sw--cvd{border-top:2px solid #ffb020}.dk-sw--oi{border-top:2px solid #c3cad6}"
)
DESK_STYLE = CSS + EXTRA_CSS + DESK_CSS


def desk_csp() -> str:
    """The market read is the live chart (same scripts and data as /chart) plus its own style block."""
    import re

    from src.dashboard.pages.chart import CHART_CSP

    style_hash = base64.b64encode(hashlib.sha256(DESK_STYLE.encode()).digest()).decode()
    return re.sub(r"style-src '[^']*'", f"style-src 'sha256-{style_hash}'", CHART_CSP, count=1)


GAMMA_NAMES = {"call_wall": "Call wall", "put_wall": "Put wall", "max_pain": "Max pain", "oi_call": "Most open calls",
               "oi_put": "Most open puts", "em_high": "Expected move high", "em_low": "Expected move low", "flip": "Gamma flip",
               "gamma_flip": "Gamma flip"}


def desk_now(desk: Mapping[str, Any], t: Any) -> str:
    """The short answer on top (Uzi 16.12.2026 17:41: "TIM ist so gestimmt, das ist der Trade. Fertig. Nächste Zone,
    wie sieht's aktuell aus?"): lean with the reasons, the trade, the status now, the next zone, why it was recomputed."""
    from src.dashboard import market_desk as md

    v = md.verdict(desk, t("de", "en"))
    if not v:
        return ""
    k = md._k
    lean = {"short": t("SHORT-Neigung", "SHORT lean"), "long": t("LONG-Neigung", "LONG lean"),
            "neutral": t("Keine Neigung: Spanne", "No lean: range")}[v["lean"]]
    strength = {"strong": t(" (klar)", " (clear)"), "weak": t(" (schwach)", " (weak)"), "none": ""}[v["strength"]]
    why = {("structure", -1): t("Struktur fällt", "structure falling"), ("structure", 1): t("Struktur steigt", "structure rising"),
           ("value", -1): t("fairer Preis wandert runter", "fair price moving lower"),
           ("value", 1): t("fairer Preis wandert hoch", "fair price moving higher"),
           ("flow", -1): t("Verkäufer führen die letzte Bewegung", "sellers led the last move"),
           ("flow", 1): t("Käufer führen die letzte Bewegung", "buyers led the last move"),
           ("usd", -1): t("Dollar-Seite drückt (USDT.D / DXY / US-Aktien)", "dollar side weighs (USDT.D / DXY / US stocks)"),
           ("usd", 1): t("Dollar-Seite hilft (USDT.D / DXY / US-Aktien)", "dollar side helps (USDT.D / DXY / US stocks)")}
    reasons = [why[(key, vote)] for key, vote in v["votes"].items() if vote]
    tr = v["trade"]
    rows = []
    if tr:
        short = tr["side"] == "short"
        side = "Short" if short else "Long"
        from src.dashboard import market_stand

        cond = market_stand.condition(tr, t("de", "en"))
        stop = (t(f"1h-Schluss über {k(tr['level'])}", f"1h close above {k(tr['level'])}") if short
                else t(f"1h-Schluss unter {k(tr['level'])}", f"1h close below {k(tr['level'])}"))
        target = t(f"Ziel {k(tr['target'])}", f"target {k(tr['target'])}") if tr.get("target") else t("Ziel offen", "target open")
        rows.append((t("Der Trade", "The trade"), t(f"{side}, wenn {cond}. {target}. Ungültig bei {stop}.",
                                                    f"{side} if {cond}. {target.capitalize()}. Invalid on a {stop}.")))
        dist = abs(v["distance_pct"] or 0)
        now = {"wait": t(f"Abwarten. Kurs {k(desk['price'])}, Marke {dist:.1f} % entfernt: kein Einstieg mitten drin.",
                         f"Wait. Price {k(desk['price'])}, level {dist:.1f} % away: no entry in the middle."),
               "at_level": t(f"Kurs ist an der Marke {k(tr['level'])}: jetzt auf den 1h-Schluss achten.",
                             f"Price is at the level {k(tr['level'])}: watch the 1h close now."),
               "target_done": t(f"Der Zug ist schon gelaufen (Kurs {k(desk['price'])} hinter dem Ziel). Nicht hinterherlaufen; Einstieg erst am Rücklauf zu {k(tr['level'])}.",
                                f"The move already ran (price {k(desk['price'])} past the target). Do not chase; entry only on a return to {k(tr['level'])}.")}[v["status"]]
        rows.append((t("Jetzt", "Now"), now))
    else:
        rows.append((t("Der Trade", "The trade"), t("Gerade keiner: keine passende Marke in dieser Richtung.", "None right now: no fitting level in this direction.")))
    broke = md.break_text(desk, t("de", "en"))
    if broke:
        rows.append((t("Der Bruch", "The break"), broke))
    zone = " · ".join(x for x in (
        f"{t('oben', 'above')}: {_safe(v['above']['title'])} {k(v['above']['price'])}" if v["above"] else "",
        f"{t('unten', 'below')}: {_safe(v['below']['title'])} {k(v['below']['price'])}" if v["below"] else "") if x)
    if zone:
        rows.append((t("Nächste Zone", "Next zone"), zone))
    from src.dashboard import maerkte_view, usd_context

    usd = usd_context.text(desk.get("usd"), t("de", "en"))
    if usd:
        rows.append((t("Dollar & US-Märkte", "Dollar & US markets"), usd))
    markets = maerkte_view.text(t("de", "en"))
    if markets:
        rows.append((t("Zusammenhang mit US-Markt & Gold", "Link to US stocks & gold"), markets))
    week = md.week_text(desk, t("de", "en"))
    if week:
        rows.append((t("Woche", "Week"), week))
    absn = [x for x in desk.get("absorptions") or [] if x["time"] >= datetime.fromisoformat(str(desk["generated_at"])).timestamp() - 6 * 3600] \
        if desk.get("generated_at") else []
    if absn:
        x = absn[-1]
        rows.append((t("Achtung", "Note"), t(f"Absorption bei {k(x['price'])}: " + ("Käufe wurden geschluckt (Decke)." if x["kind"] == "buying" else "Verkäufe wurden geschluckt (Boden)."),
                                             f"absorption at {k(x['price'])}: " + ("buying was absorbed (ceiling)." if x["kind"] == "buying" else "selling was absorbed (floor)."))))
    trig = desk.get("trigger")
    if trig:
        rows.append((t("Neu gerechnet", "Recomputed"), t(f"weil der Kurs „{trig['title']}“ {k(trig['price'])} gekreuzt hat",
                                                          f"because the price crossed “{trig['title']}” {k(trig['price'])}")))
    dl = "".join(f"<dt>{_safe(a)}</dt><dd>{b if a in (t('Nächste Zone', 'Next zone'),) else _safe(b)}</dd>" for a, b in rows)
    head = t("TIM jetzt", "TIM now") + ": " + lean + strength
    why_line = (t("Warum: ", "Why: ") + ", ".join(reasons) + ".") if reasons else ""
    return (f"<section class='dk-now dk-now--{v['lean']}' aria-label='{_safe(t('TIM jetzt', 'TIM now'))}'><h2>{_safe(head)}</h2>"
            f"<p class='dk-untested'>{_safe(md.UNTESTED[t('de', 'en')])}</p>"
            + (f"<p class='dk-why'>{_safe(why_line)}</p>" if why_line else "") + f"<dl>{dl}</dl></section>")


def chart_key(t: Any) -> str:
    """What every mark on the /desk chart is (Uzi 16.12.2026 17:32: "da steht nicht mal richtig drauf, was für eine
    Sache das ist"). Only the marks the layout tim:desk shows by default; the lines also carry their name on the chart."""
    items = (
        ("box dk-sw--vp", t("Blaue Balken je Tag", "Blue bars per day"),
         t("wie viel an welchem Preis gehandelt wurde (Tagesprofil); kräftig = Wertbereich (70 %)",
           "how much traded at each price (day profile); brighter = value area (70 %)")),
        ("poc", t("Gelber Balken", "Yellow bar"), t("POC: meistgehandelter Preis des Tages (fairer Preis)",
                                                   "POC: the most traded price of the day (fair price)")),
        ("naked", t("Gelb gestrichelt", "Yellow dashed"), t("nackter POC: alter fairer Preis, nie wieder erreicht (Magnet)",
                                                          "naked POC: an old fair price never revisited (magnet)")),
        ("trig", t("Weiße Linie", "White line"), t("Markt-Read (1h, BTC): Wenn-Dann-Marke aus den Karten oben", "Market read (1h, BTC): if-then level from the cards above")),
        ("tgt", t("Rot / grün gestrichelt", "Red / green dashed"), t("Markt-Read (1h, BTC): Ziel Short / Ziel Long", "Market read (1h, BTC): target short / target long")),
        ("val", t("Blau gestrichelt", "Blue dashed"), t("Wertbereich des letzten vollen Tages oben / unten", "value high / low of the last full day")),
        ("rng", t("Orange", "Orange"), t("Spanne mehrerer Tage (oben, POC, unten), nur wenn Tage überlappen",
                                         "range of several days (high, POC, low), only when days overlap")),
        ("mon", t("Grün / rot durchgezogen", "Green / red solid"), t("Montag-Hoch / Montag-Tief: die Marken der Woche",
                                                                 "Monday high / Monday low: the week's marks")),
        ("wk", t("Grau gestrichelt", "Grey dashed"), t("Wochenende oben / unten (Sa+So als eine ruhige Spanne)",
                                                      "weekend high / low (Sat+Sun as one quiet range)")),
        ("imb", t("Grün / rot fein gestrichelt", "Green / red fine dashed"), t("Markt-Read (1h, BTC): Kauf- / Verkaufs-Imbalance, noch nicht wieder angelaufen",
                                                                            "Market read (1h, BTC): buy / sell imbalance, not revisited yet")),
        ("abs", t("Weiß gestrichelt", "White dashed"), t("Markt-Read (1h, BTC): Absorption: eine Seite drückte, der Preis lief trotzdem dagegen",
                                                        "Market read (1h, BTC): absorption: one side pushed, price still went against it")),
        ("sess", t("Gelb gestrichelt mit Namen", "Yellow dashed with a name"), t("POC der letzten Sitzung (Asien, London, New York)",
                                                                              "POC of the last session (Asia, London, New York)")),
        ("pdh", t("Hellblau", "Light blue"), t("Vortag-Hoch / Vortag-Tief (PDH / PDL)", "previous day high / low (PDH / PDL)")),
        ("ema", t("Lila", "Purple"), t("EMA 200: dick = 4h, gestrichelt = 1h (Durchschnitt der letzten 200 Kerzen)",
                                       "EMA 200: thick = 4h, dashed = 1h (average of the last 200 candles)")),
        ("hvn", t("Hellblau dick / orange gepunktet", "Thick light blue / orange dotted"),
         t("HVN: Preis bleibt gern hängen / LVN: dünne Stelle, Preis läuft schnell durch (Summe aller Tagesprofile)",
           "HVN: price tends to stall / LVN: thin spot, price runs through fast (all day profiles added up)")),
        ("ote", t("Hellorange gepunktet", "Light orange dotted"), t("Markt-Read (1h, BTC): OTE-Zone: 61,8–78,6 % Rücklauf der letzten großen Bewegung",
                                                                   "Market read (1h, BTC): OTE zone: 61.8–78.6 % pullback of the last big move")),
        ("mopen", t("Olivgrün gestrichelt", "Olive dashed"), t("Monatsanfang: Eröffnungskurs des Monats", "monthly open")),
        ("wall", t("Grün / rot gestrichelt", "Green / red dashed"), t("Call-Wand / Put-Wand (Optionen), nur wenn nah",
                                                                     "call wall / put wall (options), only when near")),
        ("cvd", t("Unten orange / türkis", "Below orange / cyan"), t("CVD Perp / Spot: fällt = mehr Verkäufe mit Market-Order",
                                                                    "CVD perp / spot: falling = more market selling")),
        ("oi", t("Unten grau / orange", "Below grey / orange"), t("Open Interest Binance / Bybit: steigt = neue Positionen; Balken = wie ungewöhnlich (blau tief, orange hoch)",
                                                                  "open interest Binance / Bybit: rising = new positions; bars = how unusual (blue low, orange high)")),
    )
    rows = "".join(f"<li><span class='dk-sw dk-sw--{cls}'></span><span><b>{_safe(name)}</b>: {_safe(text)}</span></li>"
                   for cls, name, text in items)
    more = t("Linien weiter als 8 % vom Kurs weg stehen nur unten unter „Alle Zahlen“. Alles andere (Gamma, Liquidationen, VWAP, Struktur) unter „Ebenen einzeln“.",
             "Lines more than 8 % from the price are only listed below under “All numbers”. Everything else (gamma, liquidations, VWAP, structure) under “Single layers”.")
    return (f"<details class='dk-more'><summary>{t('Was bedeuten die Linien im Chart?', 'What do the lines on the chart mean?')}</summary>"
            f"<ul class='dk-key' aria-label='{_safe(t('Legende', 'Legend'))}'>{rows}</ul><p class='dk-note'>{_safe(more)}</p></details>")


def desk_marks(desk: Mapping[str, Any], lang: str, t: Any, each: int = 4) -> str:
    """The named marks nearest to the price, highest first, with the price between them (the lines of the /desk chart)."""
    from src.dashboard import market_desk as md

    price, lines = desk["price"], sorted(md.chart_lines(desk, lang), key=lambda x: -x["price"])
    above, below = [x for x in lines if x["price"] > price][-each:], [x for x in lines if x["price"] <= price][:each]

    def row(x: Mapping[str, Any]) -> str:
        names = x["title"].split(" · ")
        more = f" <span class='dk-dim'>+{len(names) - 2}</span>" if len(names) > 2 else ""
        return (f"<tr><td>{_safe(' · '.join(names[:2]))}{more}</td><td class='dk-num'>{md._k(x['price'])}</td>"
                f"<td class='dk-num dk-dim'>{(x['price'] / price - 1) * 100:+.1f} %</td></tr>")
    now = f"<tr class='dk-here'><td>{t('Kurs jetzt', 'Price now')}</td><td class='dk-num'>{md._k(price)}</td><td></td></tr>"
    return f"<table class='dk-table dk-marks'>{''.join(map(row, above))}{now}{''.join(map(row, below))}</table>"


def desk_plans(desk: Mapping[str, Any], lang: str, t: Any) -> str:
    """The if-then cards."""
    from src.dashboard import market_desk as md

    cards = "".join(f"<article class='dk-card {'dk-long' if plan['side'] == 'long' else 'dk-short'}'><h2>{_safe(t('Wenn-Dann', 'If-then'))} {n}</h2>"
                    f"<p>{_safe(plan['text'])}</p></article>" for n, plan in enumerate(md.reading(desk, lang)["plans"], 1))
    return f"<div class='dk-read'>{cards}</div>" if cards else ""


def desk_topics(desk: Mapping[str, Any], lang: str) -> str:
    """Auction, price and flow (Uzi 28.12.2026: "das würde ich auch nochmal überarbeiten"; before: 15 boxes of the same
    weight): per topic the direction, one sentence and one picture; every table is folded below. Same block on /desk and /chart."""
    from src.dashboard import market_desk as md

    de = lang == "de"
    t = (lambda d, e: d) if de else (lambda d, e: e)
    r, votes = md.reading(desk, lang), (md.verdict(desk, lang) or {"votes": {}})["votes"]

    def topic(cls: str, title: str, vote: str, text: str, picture: str, details: str) -> str:
        side = {1: "up", -1: "down"}.get(votes.get(vote, 0), "flat")
        word = {"up": t("▲ hoch", "▲ up"), "down": t("▼ runter", "▼ down"), "flat": t("– neutral", "– neutral")}[side]
        return (f"<article class='dk-topic {cls}'><h2>{_safe(title)} <span class='dk-tag dk-tag--{side}'>{word}</span></h2><p>{_safe(text)}</p>{picture}"
                f"<details class='dk-more'><summary>{t('Alle Zahlen', 'All numbers')}</summary>{details}</details></article>")
    a, f, pos, s = desk["auction"], desk.get("flow"), desk["positioning"], desk["series"]
    yes, no = t("ja", "yes"), "–"
    warn = f"<span class='dk-tag dk-tag--warn'>{yes}</span>"
    tpo = "".join(f"<tr><td>{_safe(x['label'])}{' ' + t('(läuft)', '(running)') if x['running'] else ''}</td>"
                  f"<td class='dk-num'>{x['val'] or 0:,.0f}–{x['vah'] or 0:,.0f}</td><td class='dk-num'>{x['poc'] or 0:,.0f}</td>"
                  f"<td>{warn if x['poor_high'] else no}</td>"
                  f"<td>{warn if x['poor_low'] else no}</td></tr>" for x in a["tpo"])
    naked = "".join(f"<tr><td>{_safe(x['label'])}</td><td class='dk-num'>{x['price']:,.0f}</td></tr>" for x in a["naked"])
    thin = ", ".join(f"{x:,.0f}–{y:,.0f}" for x, y in a["thin"]) or t("keine nahe am Preis", "none near price")
    sess_names = {"asia": t("Asien", "Asia"), "london": "London", "ny": "New York"}
    sess = "".join(f"<tr><td>{_safe(x['day'])} {_safe(sess_names[x['name']])}{' ' + t('(läuft)', '(running)') if x['running'] else ''}</td>"
                   f"<td class='dk-num'>{x['val']:,.0f}–{x['vah']:,.0f}</td><td class='dk-num'>{x['poc']:,.0f}</td></tr>"
                   for x in desk.get("sessions") or [])
    berlin = ZoneInfo("Europe/Berlin")
    imb = "".join(f"<tr><td>{t('Kauf', 'Buy') if z['side'] == 'buy' else t('Verkauf', 'Sell')} · {datetime.fromtimestamp(z['time'], berlin).strftime('%d.%m. %H:%M')}</td>"
                  f"<td class='dk-num'>{z['low']:,.0f}–{z['high']:,.0f}</td></tr>" for z in desk.get("imbalances") or [])
    absb = "".join(f"<tr><td>{datetime.fromtimestamp(x['time'], berlin).strftime('%d.%m. %H:%M')}</td>"
                   f"<td>{t('Käufe geschluckt', 'buying absorbed') if x['kind'] == 'buying' else t('Verkäufe geschluckt', 'selling absorbed')}</td>"
                   f"<td class='dk-num'>{x['price']:,.0f}</td></tr>" for x in desk.get("absorptions") or [])
    ladder = (
        f"<div class='dk-box'><h3>{t('Wert je Tag (Kasten = 70 % Wertbereich, weiße Linie = fairer Preis)', 'Value per day (box = 70 % value area, white line = fair price)')}</h3>"
        f"{md.value_ladder(desk, de)}<p class='dk-legend'><span>{t('Treppe = Wert wandert', 'staircase = value migrates')}</span>"
        f"<span>{t('übereinander = überlappt (orange = eine Spanne)', 'on top of each other = overlap (orange = one range)')}</span>"
        f"<span>{t('blau = dünne Stelle', 'blue = thin area')}: {_safe(thin)}</span></p></div>")
    auction = topic("dk-a", t("1 Auktion", "1 Auction"), "value", r["auction"], ladder,
        f"<div class='dk-box'><h3>{t('TPO je Tag', 'TPO per day')}</h3><table class='dk-table'><tr><th>{t('Tag', 'Day')}</th><th>{t('Wert', 'Value')}</th>"
        f"<th>TPOC</th><th>Poor high</th><th>Poor low</th></tr>{tpo}</table>"
        f"<p class='dk-legend'><span>{t('Poor high/low = Auktion dort nicht fertig, wird oft nochmal angelaufen', 'poor high/low = auction unfinished there, often revisited')}</span></p></div>"
        f"<div class='dk-box'><h3>{t('Woche: Wochenende und Montag', 'Week: weekend and Monday')}</h3>"
        + (f"<p class='dk-none'>{_safe(md.week_text(desk, lang))}</p>" if desk.get("week") else f"<p class='dk-none'>{t('noch zu wenig Daten', 'not enough data yet')}</p>")
        + f"<p class='dk-legend'><span>{t('Wochenende = ruhige Spanne (Sa+So als ein Berg); Montag-Hoch/-Tief = Marken der Woche', 'weekend = quiet range (Sat+Sun as one profile); Monday high/low = the week\u2019s marks')}</span></p></div>"
        f"<div class='dk-box'><h3>{t('Sitzungen (je ein Berg: Asien, London, New York)', 'Sessions (one profile each: Asia, London, New York)')}</h3>"
        + (f"<table class='dk-table'><tr><th>{t('Sitzung', 'Session')}</th><th>{t('Wert', 'Value')}</th><th>POC</th></tr>{sess}</table>" if sess else f"<p class='dk-none'>–</p>")
        + f"<p class='dk-legend'><span>{t('Zeiten: Asien 01–09, London 09–14, New York 14–01 Uhr deutscher Zeit', 'times (Berlin): Asia 01–09, London 09–14, New York 14–01')}</span></p></div>"
        f"<div class='dk-box'><h3>{t('Nackte POCs (noch nicht wieder erreicht)', 'Naked POCs (not traded again yet)')}</h3>"
        + (f"<table class='dk-table'>{naked}</table>" if naked else f"<p class='dk-none'>{t('keine in der Nähe', 'none nearby')}</p>") + "</div>")
    fund = pos.get("funding")
    if f:
        def mn(v: float) -> str:
            return f"{v / 1e6:,.1f}M $"
        frow = (f"<table class='dk-table'><tr><td>{t('Bewegung', 'Move')}</td><td class='dk-num'>{f['from']:,.0f} → {f['to']:,.0f} ({f['move_pct']:+.1f} %)</td></tr>"
                f"<tr><td>Open interest</td><td class='dk-num'>{'–' if f['oi_pct'] is None else format(f['oi_pct'], '+.1f') + ' %'}</td></tr>"
                f"<tr><td>CVD perp</td><td class='dk-num'>{'–' if f['cvd_btc'] is None else format(f['cvd_btc'], '+,.0f') + ' BTC'}</td></tr>"
                f"<tr><td>{t('Große Liquidationen Longs / Shorts', 'Big liquidations longs / shorts')}</td><td class='dk-num'>{(mn(f['liq_long_usd']) + ' / ' + mn(f['liq_short_usd'])) if f['liq_long_usd'] + f['liq_short_usd'] else t('keine erfasst', 'none recorded')}</td></tr></table>")
    else:
        frow = f"<p class='dk-none'>{t('keine große Bewegung', 'no big move')}</p>"
    lines = (
        f"<div class='dk-box'><h3>{t('CVD Perp, 3 Tage (Käufer minus Verkäufer)', 'CVD perp, 3 days (buyers minus sellers)')}</h3>"
        f"{md.spark(s['cvd_perp'], '#22d3ee', zero=True)}</div>"
        f"<div class='dk-box'><h3>{t('Open Interest, 3 Tage (steigt = neue Positionen)', 'Open interest, 3 days (rising = new positions)')}</h3>"
        f"{md.spark(s['oi'], '#f5a524')}</div>")
    flow = topic("dk-f", "3 Flow", "flow", r["flow"], lines,
        f"<div class='dk-box'><h3>{t('Letzte große Bewegung gemessen', 'Last big move measured')}</h3>{frow}</div>"
        f"<div class='dk-box'><h3>{t('Imbalances (gestapelt, noch nicht wieder angelaufen)', 'Imbalances (stacked, not revisited yet)')}</h3>"
        + (f"<table class='dk-table'>{imb}</table>" if imb else f"<p class='dk-none'>{t('keine offenen in der Nähe', 'none open nearby')}</p>")
        + f"<p class='dk-legend'><span>{t('mind. 3 Preise übereinander, eine Seite 4-mal stärker; Kauf = oft Halt darunter, Verkauf = oft Decke darüber', 'at least 3 prices in a row, one side 4x stronger; buy = often support, sell = often resistance')}</span></p></div>"
        f"<div class='dk-box'><h3>{t('Absorption, 4 Tage', 'Absorption, 4 days')}</h3>"
        + (f"<table class='dk-table'>{absb}</table>" if absb else f"<p class='dk-none'>{t('keine klare in 4 Tagen', 'none clear in 4 days')}</p>")
        + f"<p class='dk-legend'><span>{t('eine Seite drückt klar (Delta ≥ 6 %), der Preis schließt trotzdem dagegen: die wartenden Orders haben gewonnen', 'one side clearly aggressive (delta ≥ 6 %), price still closes against it: resting orders won')}</span></p></div>"
        f"<div class='dk-box'><h3>{t('CVD Spot, 3 Tage', 'CVD spot, 3 days')}</h3>{md.spark(s['cvd_spot'], '#4c8dff', zero=True)}</div>"
        f"<div class='dk-box'><h3>Funding</h3><p class='dk-none'>{'–' if fund is None else format(fund, '+.4f') + ' % / 8h'}</p>"
        f"{md.spark(s['funding'], '#c084fc', height=50, zero=True, label=lambda v: format(v, '+.4f') + ' %')}</div>")
    gamma = pos.get("gamma")
    grow = "".join(f"<tr><td>{_safe(GAMMA_NAMES.get(x['key'], x['label']))}</td><td class='dk-num'>{x['price']:,.0f}</td></tr>"
                   for x in (gamma or {}).get("levels") or [])
    liq = "".join(f"<tr><td>{_safe(x['label'])}</td><td class='dk-num'>{x['price']:,.0f}</td></tr>" for x in pos["liq"])
    pr = desk["price_read"]
    struct = {"down": t("runter", "down"), "up": t("hoch", "up"), "mixed": t("gemischt", "mixed")}[pr["structure"]]
    mk = desk.get("marks") or {}
    ote = mk.get("ote")
    ote_where = {"inside": t("Kurs ist drin", "price is inside"), "above": t("Kurs darüber", "price above"),
                 "below": t("Kurs darunter", "price below"), "broken": t("Bewegung ganz zurückgelaufen, ungültig", "leg fully undone, void")}
    def _rel(v: Any) -> str:
        return "" if not isinstance(v, (int, float)) else f" <span class='dk-dim'>({(v / desk['price'] - 1) * 100:+.1f} %)</span>"
    marks_rows = "".join(
        f"<tr><td>{_safe(name)}</td><td class='dk-num'>{md._k(v)}{_rel(v)}</td></tr>" for name, v in (
            (t("Vortag-Hoch (PDH)", "Previous day high (PDH)"), mk.get("pdh")), (t("Vortag-Tief (PDL)", "Previous day low (PDL)"), mk.get("pdl")),
            (t("Vorwochen-Hoch", "Last week high"), mk.get("pwh")), (t("Vorwochen-Tief", "Last week low"), mk.get("pwl")),
            ("EMA 200 (1h)", mk.get("ema_1h")), (t("EMA 200 (4h, ungefähr)", "EMA 200 (4h, approx.)"), mk.get("ema_4h")),
            (t("Monatsanfang", "Monthly open"), mk.get("month_open"))))
    if ote:
        marks_rows += (f"<tr><td>OTE {'Long' if ote['side'] == 'long' else 'Short'} (0.618–0.786)</td>"
                       f"<td class='dk-num'>{md._k(ote['low'])}–{md._k(ote['high'])}</td></tr>"
                       f"<tr><td colspan='2' class='dk-dim'>{t('aus der Bewegung', 'from the move')} {md._k(ote['leg_from'])} → {md._k(ote['leg_to'])}, "
                       f"{_safe(ote_where[ote['where']])}</td></tr>")
    nd = (desk.get("auction") or {}).get("nodes") or {}
    node_rows = "".join(
        f"<tr><td><span class='dk-tag'>{kind.upper()}</span> {md._k(z['low'])}–{md._k(z['high'])}</td>"
        f"<td class='dk-num'>{md._k(z['mid'])}{_rel(z['mid'])}</td></tr>"
        for kind in ("hvn", "lvn") for z in nd.get(kind) or [])
    price_text = r["price"]
    if (pr.get("break") or {}).get("state") in ("holding", "confirmed"):  # the vote follows the break, the sentence alone names the old pattern
        price_text += " " + md.break_text(desk, lang)
    marks = f"<div class='dk-box'><h3>{t('Nächste Marken über und unter dem Kurs', 'Nearest marks above and below the price')}</h3>{desk_marks(desk, lang, t)}</div>"
    position = topic("dk-p", t("2 Preis", "2 Price"), "structure", price_text, marks,
        f"<div class='dk-box'><h3>{t('Struktur', 'Structure')}</h3><table class='dk-table'>"
        f"<tr><td>{_safe(pr['tf'])}</td><td><span class='dk-tag dk-tag--{_safe(pr['structure'])}'>{_safe(struct)}</span></td></tr>"
        f"<tr><td>{t('Letztes Hoch', 'Last swing high')}</td><td class='dk-num'>{md._k(pr['last_high'])}</td></tr>"
        f"<tr><td>{t('Letztes Tief', 'Last swing low')}</td><td class='dk-num'>{md._k(pr['last_low'])}</td></tr>"
        f"<tr><td>{t('Spanne 36 h', 'Range 36 h')}</td><td class='dk-num'>{md._k(pr['low_edge'])}–{md._k(pr['high_edge'])}</td></tr></table></div>"
        f"<div class='dk-box'><h3>{t('Marken: Vortag, 200er-Linie, OTE, Monat', 'Marks: previous day, 200 EMA, OTE, month')}</h3>"
        + (f"<table class='dk-table'>{marks_rows}</table>" if marks_rows else "<p class='dk-none'>–</p>") + "</div>"
        f"<div class='dk-box'><h3>{t('Volumen-Zonen (HVN = hängt, LVN = läuft durch)', 'Volume zones (HVN = sticks, LVN = runs through)')}</h3>"
        + (f"<table class='dk-table'>{node_rows}</table>" if node_rows else "<p class='dk-none'>–</p>") + "</div>"
        f"<div class='dk-box'><h3>{t('Gamma (Deribit-Optionen)', 'Gamma (Deribit options)')}"
        + (f" · {_safe(str(gamma.get('regime') or '').replace('_', ' ').lower())}" if gamma else "") + "</h3>"
        + (f"<table class='dk-table'>{grow}</table>" if grow else f"<p class='dk-none'>{t('kein frischer Stand', 'no fresh snapshot')}</p>") + "</div>"
        f"<div class='dk-box'><h3>{t('Liquidations-Cluster (Modell)', 'Liquidation clusters (model)')}</h3>"
        + (f"<table class='dk-table'>{liq}</table>" if liq else "<p class='dk-none'>–</p>") + "</div>")
    return "<div class='dk-cols'>" + auction + position + flow + "</div>"


def desk_page(desk: Mapping[str, Any] | None, lang: str) -> str:
    """BTC market read (Uzi 16.12.2026): live reading on top, the real chart, then auction, flow and positioning."""
    import json

    from src.dashboard import market_desk as md

    de = lang == "de"
    t = (lambda d, e: d) if de else (lambda d, e: e)
    title = t("Markt-Read BTC", "BTC market read")
    bar = ("<div class='rd-bar'>" + "".join(f"<a href='/desk?lang={lg}'" + (" aria-current='page'" if (lg == "de") == de else "") +
                                            f">{label}</a>" for lg, label in (("en", "English"), ("de", "Deutsch"))) + "</div>")
    if not desk or desk.get("status") != "OK":
        body = (f"<section class='cc-section'>{bar}<h1>{_safe(title)}</h1><p class='dk-none'>" +
                t("Die Rechnung läuft noch, bitte in einer Minute neu laden.", "The read is being computed, please reload in a minute.") +
                "</p></section>")
        return shell(title, "/desk", body, extra_css=DESK_CSS, disclaimer=READING_DISCLAIMER)
    stamp = desk_stamp(desk)
    head = _old_note(md.stale_since(desk), 0, de) + (f"<div class='dk-head'><h1>{_safe(title)}</h1><span class='dk-px'>{desk['price']:,.0f}</span>"
            f"<span class='dk-stamp'>{t('TIM-Lesart von', 'TIM read of')} {_safe(stamp)} Berlin · "
            f"{t('neu gerechnet alle 5 Minuten und sofort, wenn der Kurs eine Linie kreuzt', 'recomputed every 5 minutes and at once when the price crosses a line')}</span></div>")
    from src.dashboard import basis_view, market_stand

    stand = market_stand.line(desk, "de" if de else "en", note=t(
        "Diese eine Zeile steht gleich auf Markt-Read, Bitcoin und unter dem Chart. Alles darunter ist die Begründung.",
        "This one line is the same on Market read, Bitcoin and under the chart. Everything below is the reasoning."))
    mood = desk.get("group_mood")
    read = (desk_plans(desk, "de" if de else "en", t) +
            f"<p class='dk-note'>{t('Papier-Karte, kein Signal, keine Order. Regeln sind erste Schätzwerte, ungetestet.', 'Paper map, not a signal, no orders. The rules are first estimates, untested.')}"
            + (f" {t('Stimmung der Gruppe', 'Group mood')}: <span class='dk-tag dk-tag--{_safe(mood)}'>{_safe({'up': t('hoch', 'up'), 'down': t('runter', 'down'), 'mixed': t('gemischt', 'mixed')}[mood])}</span>"
               if mood else "") + "</p>")
    chart = (
        f"<section class='cc-section tc-live' id='tc-live' data-lang='{'de' if de else 'en'}' data-symbol='BTCUSDT' data-tf='1h'"
        f" data-layout='tim:desk' data-space='desk2' data-lines='{_safe(json.dumps(md.chart_lines(desk, lang)))}'>"
        "<div class='tc-pane' id='tc-pane'>"
        f"<nav class='tc-tabs' aria-label='Timeframe'><span class='tc-tabs__sep'>{t('BTC Perp · Layout Markt-Read', 'BTC perp · market read layout')}</span></nav>"
        "<div class='tc-live__bar'><div class='tc-live__layoutbox'><div id='tc-live-layouts' class='tc-live__layouts'></div>"
        f"<details class='tc-live__edit'><summary>{t('Ebenen einzeln', 'Single layers')}</summary><div id='tc-live-layers' class='tc-live__layers'></div></details></div>"
        f"<div class='tc-live__actions'><button type='button' class='tc-tab' data-action='now'>{t('Zu jetzt', 'Go to now')}</button>"
        f"<button type='button' class='tc-tab' data-action='fit'>{t('Alles zeigen', 'Show all')}</button></div></div>"
        "<div class='tc-live__frame'><p id='tc-live-legend' class='tc-live__legend'></p>"
        "<div id='tc-live-chart' class='tc-live__chart' role='img' aria-label='BTC chart'></div></div>"
        f"<p id='tc-live-status' class='cc-note tc-live__status'>{t('Chart lädt …', 'Chart loading…')}</p></div>"
        f"<script src='{LIB_PATH}'></script><script src='{APP_SRC}'></script></section>" + chart_key(t))
    body = (f"<section class='cc-section'>{bar}<div id='tc-text' data-fresh>{head}{stand}{desk_now(desk, t)}{read}</div><p id='tc-text-age' class='cc-note' hidden></p></section>" + "<div id='tc-basis' data-fresh>" + basis_view.block("de" if de else "en") + "</div>" + chart +
            f"<section class='cc-section'><div id='tc-more' data-fresh>{desk_topics(desk, 'de' if de else 'en')}</div></section>")
    return shell(title, "/desk", body, extra_css=DESK_CSS, disclaimer=READING_DISCLAIMER)


ARCHIVE_CSS = READING_CSS + (
    ".wb-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px}"
    ".wb-card{display:flex;flex-direction:column;gap:8px;padding:14px 16px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}"
    ".wb-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px}"
    ".wb-head h3{margin:0;font-size:1.1rem}.wb-price{font-family:var(--font-mono);color:var(--text-soft);font-size:.9rem}"
    ".wb-img{display:block;width:100%;height:auto;aspect-ratio:16/10;object-fit:contain;background:#0d1117;border-radius:8px;border:1px solid var(--line)}"
    ".wb-look{margin:0;font-weight:600}.wb-p{margin:0;line-height:1.45}.wb-soft{margin:0;color:var(--text-soft);font-size:.88rem}"
    ".wb-lean{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.82rem;font-weight:600;border:1px solid var(--line)}"
    ".wb-up{color:#3ddc97;border-color:#3ddc97}.wb-down{color:#ff6b6b;border-color:#ff6b6b}.wb-none{color:#9aa4b2}"
    ".wb-paths{margin:0;padding:0;list-style:none;display:grid;gap:6px}"
    ".wb-paths li{padding:8px 10px;border:1px solid var(--line);border-left-width:4px;border-radius:8px;font-size:.92rem}"
    ".wb-a{border-left-color:#ff6b6b}.wb-b{border-left-color:#3ddc97}.wb-warn{border-left-color:#ffc53d}"
    ".wb-old{color:#ffc53d;font-weight:600;font-size:.88rem}.wb-more{align-self:flex-start;margin-top:auto;padding:6px 12px;border:1px solid var(--line);border-radius:8px;text-decoration:none}"
    ".wb-deep .wb-img{margin:0 0 12px}"
    ".wb-group h2{margin:0 0 10px;font-size:1.25rem}.wb-group{scroll-margin-top:80px}"
    ".wb-group .wb-grid{grid-template-columns:repeat(auto-fill,minmax(min(460px,100%),1fr))}.wb-card .wb-more{width:100%;text-align:center;box-sizing:border-box}"
    ".gv-mood{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:0 0 10px}"
    ".gv-sum{margin:0 0 10px;line-height:1.55;font-size:1.02rem}"
    ".gv-themes{margin:0;padding-left:20px;display:grid;gap:4px}"
    ".gv-mixed{color:#ffc53d;border-color:#ffc53d}"
    ".gv-score{font-family:var(--font-mono);font-size:.85rem;color:var(--text-soft)}"
)
ARCHIVE_STYLE = CSS + EXTRA_CSS + ARCHIVE_CSS


def archive_csp() -> str:
    """The analysis page is plain HTML (no script) with its own style block; pictures come from this server."""
    style_hash = base64.b64encode(hashlib.sha256(ARCHIVE_STYLE.encode()).digest()).decode()
    return (f"default-src 'none'; style-src 'sha256-{style_hash}'; script-src 'none'; connect-src 'none'; img-src 'self' data:; "
            "font-src 'none'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _board_old(value: str, every: float | None) -> bool:
    """True when a card is clearly older than the job's rhythm (Uzi 24.12.2026: "nicht aktuell"): over twice as old, at least 90 minutes."""
    try:
        age = (datetime.now(ZoneInfo("Europe/Berlin")) - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError):
        return True
    return age > max(2 * (every or 1) * 3600, 5400)


def _board_every(every: float, de: bool) -> str:
    if every < 1:
        minutes = round(every * 60)
        return f"alle {minutes} Minuten" if de else f"{minutes} minutes"
    if every == 1:
        return "jede Stunde" if de else "hour"
    return f"alle {every:g} Stunden" if de else f"{every:g} hours"


def _board_stamp(value: str) -> str:
    try:
        return _safe(datetime.fromisoformat(value).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M"))
    except (TypeError, ValueError):
        return "–"


def _board_lean(lean: str | None, de: bool) -> str:
    label = {"up": ("Tendenz hoch", "Leaning up"), "down": ("Tendenz runter", "Leaning down")}.get(lean or "", ("Keine Tendenz", "No lean"))
    return f"<span class='wb-lean wb-{_safe(lean or 'none')}'>{label[0] if de else label[1]}</span>"


def _board_paths(text: Mapping[str, str]) -> str:
    rows = [f"<li class='wb-a'>{_safe(text['a'])}</li>", f"<li class='wb-b'>{_safe(text['b'])}</li>"]
    if text.get("warn"):
        rows.append(f"<li class='wb-warn'>{_safe(text['warn'])}</li>")
    return "<ul class='wb-paths'>" + "".join(rows) + "</ul>"


def board_page(board: Mapping[str, Any], market: str | None, lang: str, stand: str = "") -> str:
    """TIM's watch board (Uzi 15.12.2026): one place per market with the chart and TIM's current observation;
    a click opens the deeper version (all pictures, background, what happened since) that the local job prepared."""
    from src.dashboard.watch_board import grouped

    de = lang == "de"
    markets = list(board.get("markets") or [])
    title = "TIM beobachtet gerade" if de else "What TIM is watching"
    every = board.get("every_h")
    when = _board_stamp(datetime.fromtimestamp(board["built"], ZoneInfo("Europe/Berlin")).isoformat()) if board.get("built") else "–"
    intro = ((f"Je Markt ein Chart und TIMs aktuelle Beobachtung: worauf TIM schaut und die zwei Wege. "
              f"Ein Klick zeigt die tiefere Analyse. Neu {_board_every(every, True)}, zuletzt {when}." if every else
              "Je Markt ein Chart und TIMs aktuelle Beobachtung.") if de else
             (f"One place per market: a chart and TIM's current observation, what TIM looks at and the two paths. "
              f"Click for the deeper analysis. Refreshed every {_board_every(every, False)}, last {when}." if every else
              "One place per market: a chart and TIM's current observation."))
    current = next((m for m in markets if m["market"] == market), None)

    def link(lg: str, label: str, on: bool) -> str:
        extra = f"m={_safe(current['market'])}&amp;" if current else ""
        return f"<a href='/analyses?{extra}lang={lg}'" + (" aria-current='page'" if on else "") + f">{_safe(label)}</a>"

    bar = "<div class='rd-bar'>" + link("en", "English", not de) + link("de", "Deutsch", de) + "</div>" + stand
    img = lambda name, alt: f"<img class='wb-img' src='/analyses/img/{_safe(name)}' alt='{_safe(alt)}' loading='lazy'>"
    if current:  # the deeper analysis of one market
        if _board_old(current["as_of"], every):
            bar += f"<p class='sev sev--warn'>{'Achtung: veraltet, Stand' if de else 'Note: out of date, as of'} {_board_stamp(current['as_of'])}.</p>"
        m, t = current, current["text"]["de" if de else "en"]
        name = m["name"]["de" if de else "en"]
        pics = "".join(img(n, name) for n in m["images"])
        follow = f"<p class='wb-p'>{_safe(m['follow']['de' if de else 'en'])}</p>" if m.get("follow") else ""
        bg = f"<p class='wb-soft'>{_safe(t['bg'])}</p>" if t.get("bg") else ""
        back = f"<a class='wb-more' href='/analyses?lang={'de' if de else 'en'}'>{'← Alle Märkte' if de else '← All markets'}</a>"
        body = (_hero(f"{name} · {'tiefere Analyse' if de else 'deeper analysis'}", intro) + f"<section class='cc-section'>{bar}{back}</section>"
                f"<section class='cc-section wb-deep'><div class='wb-head'><h3>{_safe(name)} {_board_lean(m['lean'], de)}</h3>"
                f"<span class='wb-price'>{_safe(m['price'])} · {_board_stamp(m['as_of'])}</span></div>"
                f"<p class='wb-look'>{_safe(t['look'])}</p><p class='wb-p'>{_safe(t['struct'])} {_safe(t['lean'])}</p>{_board_paths(t)}"
                f"{follow}{bg}<p class='wb-soft'>{'Boden' if de else 'Floor'} {_safe(m['floor'])} · {'Decke' if de else 'Ceiling'} {_safe(m['ceil'])}</p>"
                f"{pics}</section>")
        return shell(title, "/analyses", body, extra_css=ARCHIVE_CSS, disclaimer=READING_DISCLAIMER)

    def card_html(m: Mapping[str, Any]) -> str:
        t = m["text"]["de" if de else "en"]
        name = m["name"]["de" if de else "en"]
        # the job may name the overview picture ("card", Uzi 16.12.: BTC map first in the deeper analysis); else the 2nd
        card = m.get("card") or (m["images"][1] if len(m["images"]) > 1 else m["images"][0] if m["images"] else None)
        pic = img(card, name) if card else ""
        follow = f"<p class='wb-soft'>{_safe(m['follow']['de' if de else 'en'])}</p>" if m.get("follow") else ""
        old = _board_old(m["as_of"], every)
        age = (f"<span class='wb-old'>{'ALT' if de else 'OLD'} · {_board_stamp(m['as_of'])}</span>" if old
               else f"<span class='wb-soft'>{'Stand' if de else 'As of'} {_board_stamp(m['as_of'])}</span>")
        return (
            f"<article class='wb-card'><div class='wb-head'><h3>{_safe(name)}</h3><span class='wb-price'>{_safe(m['price'])}</span></div>{age}"
            f"{pic}<p class='wb-look'>{_safe(t['look'])}</p><p class='wb-p'>{_board_lean(m['lean'], de)} {_safe(t['lean'])}</p>"
            f"{_board_paths(t)}{follow}"
            f"<a class='wb-more' href='/analyses?m={_safe(m['market'])}&amp;lang={'de' if de else 'en'}'>{'Tiefere Analyse →' if de else 'Deeper analysis →'}</a></article>")
    groups = grouped(markets)
    jump = "".join(f"<a href='#{key}'>{_safe(name['de' if de else 'en'])} ({len(members)})</a>" for key, name, members in groups)
    sections = "".join(
        f"<section class='cc-section wb-group' id='{key}'><h2>{_safe(name['de' if de else 'en'])}</h2>"
        f"<div class='wb-grid'>{''.join(card_html(m) for m in members)}</div></section>" for key, name, members in groups)
    if not groups:
        sections = f"<p class='pj-empty'>{'Gerade keine Beobachtung vorbereitet.' if de else 'No observation prepared right now.'}</p>"
    body = _hero(title, intro) + f"<section class='cc-section'>{bar}<nav class='rd-bar'>{jump}</nav></section>{sections}"
    return shell(title, "/analyses", body, extra_css=ARCHIVE_CSS, disclaimer=READING_DISCLAIMER)


def _group_lean(lean: str | None, de: bool) -> str:
    if lean == "mixed":
        return f"<span class='wb-lean gv-mixed'>{'Gemischt' if de else 'Mixed'}</span>"
    label = {"up": ("Eher bullisch", "Leaning bullish"), "down": ("Eher bärisch", "Leaning bearish")}.get(lean or "", ("Keine klare Richtung", "No clear lean"))
    return f"<span class='wb-lean wb-{_safe(lean or 'none')}'>{label[0] if de else label[1]}</span>"


NAME_CSS = (".nm-form{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.nm-form input{flex:1;min-width:180px;padding:10px;"
            "font-size:16px;border-radius:8px;border:1px solid #3a4150;background:#11151c;color:inherit}"
            ".nm-form button{padding:10px 18px;font-size:16px;border-radius:8px;border:0;background:#2f81f7;color:#fff}")
NAME_STYLE = CSS + EXTRA_CSS + ARCHIVE_CSS + NAME_CSS


def name_csp() -> str:
    """Like the analysis page, but its one form may send to this site (a plain GET, no script)."""
    style_hash = base64.b64encode(hashlib.sha256(NAME_STYLE.encode()).digest()).decode()
    return (f"default-src 'none'; style-src 'sha256-{style_hash}'; script-src 'none'; connect-src 'none'; img-src 'self' data:; "
            "font-src 'none'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def name_page(wrong: bool = False) -> str:
    """Asks a member once per device who they are (Uzi 16.12.2026); the device keeps the name."""
    hint = "<p class='pj-empty'>Bitte nur Buchstaben, Zahlen, Leerzeichen, Punkt oder Bindestrich, höchstens 32 Zeichen.</p>" if wrong else ""
    body = _hero("Wer bist du?", "Bitte einmal deinen Namen eingeben. Dieses Gerät merkt ihn sich, danach geht es direkt zu TIM.")
    body += (f"<section class='cc-section'>{hint}<form class='nm-form' method='get' action='/name'>"
             "<input name='n' maxlength='32' required autocomplete='name' placeholder='Dein Name' aria-label='Dein Name'>"
             "<button type='submit'>Weiter</button></form></section>")
    return shell("Wer bist du?", "/name", body, extra_css=ARCHIVE_CSS + NAME_CSS, disclaimer=READING_DISCLAIMER)


def logins_page(entries: list[Mapping[str, Any]]) -> str:
    """Who logged in with which device (Uzi 16.12.2026), newest first; only the owner sees this page."""
    users: dict[str, dict[str, Any]] = {}
    for e in entries:  # one row per person (typed name), else per login
        u = users.setdefault(e.get("person") or e["user"], {"last": e["t"], "role": e["role"], "devices": set()})
        u["devices"].add(e["device"] + (f" #{e['device_id']}" if e.get("device_id") else ""))
    stamp = lambda t: _board_stamp(datetime.fromtimestamp(t, ZoneInfo("Europe/Berlin")).isoformat())  # noqa: E731
    who = "".join(f"<tr><td>{_safe(name)}</td><td>{'Besitzer' if u['role'] == 'owner' else 'Mitglied'}</td>"
                  f"<td>{stamp(u['last'])}</td><td>{_safe(', '.join(sorted(u['devices'])))}</td></tr>" for name, u in users.items())
    rows = "".join(f"<tr><td>{stamp(e['t'])}</td><td>{_safe(e.get('person') or '–')}</td><td>{_safe(e['user'])}</td>"
                   f"<td>{_safe(e['device'])}{' #' + _safe(e['device_id']) if e.get('device_id') else ''}</td><td>{_safe(e['ip'])}</td></tr>"
                   for e in entries)
    intro = ("Wer sich mit welchem Gerät angemeldet hat. Der Name ist selbst eingegeben, die Gerätenummer bleibt je Gerät gleich. "
             "Ein Eintrag je Person, Gerät und Adresse höchstens alle 6 Stunden. Nur für dich sichtbar.")
    body = _hero("Anmeldungen", intro)
    if not entries:
        body += "<section class='cc-section'><p class='pj-empty'>Noch keine Anmeldung aufgezeichnet.</p></section>"
    else:
        body += (f"<section class='cc-section'><h3>Benutzer</h3><table><tr><th>Name</th><th>Rolle</th><th>Zuletzt</th><th>Geräte</th></tr>{who}</table>"
                 f"<h3>Verlauf</h3><table><tr><th>Zeit</th><th>Name</th><th>Login</th><th>Gerät</th><th>Adresse</th></tr>{rows}</table></section>")
    return shell("Anmeldungen", "/logins", body, extra_css=ARCHIVE_CSS, disclaimer=READING_DISCLAIMER)


def group_page(view: Mapping[str, Any], lang: str, owner: bool = False) -> str:
    """The signal group's view (Uzi 16.12.2026): how the group leans, what it thinks, which coins are current and
    what the main voices say. Everything comes from the local job's file; community opinion, no signal.

    Uzi 26.12.2026 ("gruppe privat"): only the owner sees names and the group's own words, which can carry who
    bought how much. A member gets the mood and each coin's lean and interest, nothing a person wrote."""
    de = lang == "de"
    lg = "de" if de else "en"
    named = (view.get("title") or {}).get(lg) if owner else None  # the local title can name the group
    title = named or ("Gruppen-Sicht" if de else "Group view")
    every = view.get("every_h")
    when = _board_stamp(datetime.fromtimestamp(view["built"], ZoneInfo("Europe/Berlin")).isoformat()) if view.get("built") else "–"
    parts = ("Richtung, Thesen, aktuelle Coins und die wichtigsten Stimmen" if owner else "Richtung und aktuelle Coins") if de else \
        ("direction, theses, current coins and the main voices" if owner else "direction and current coins")
    intro = ((f"Was die Signalgruppe gerade denkt: {parts}, "
              f"zusammengefasst aus ihren Beiträgen. Meinung der Gruppe, kein Signal von TIM. Neu alle {every:g} Stunden, zuletzt {when}."
              if every else "Was die Signalgruppe gerade denkt, zusammengefasst aus ihren Beiträgen.") if de else
             (f"What the signal group thinks right now: {parts}, summed up from "
              f"their posts. Group opinion, not a TIM signal. Refreshed every {every:g} hours, last {when}."
              if every else "What the signal group thinks right now, summed up from their posts."))
    links = "".join(f"<a href='/group?lang={code}'" + (" aria-current='page'" if code == lg else "") + f">{label}</a>"
                    for code, label in (("en", "English"), ("de", "Deutsch")))
    bar = f"<div class='rd-bar'>{links}</div>"
    if not view.get("built"):
        body = _hero(title, intro) + f"<section class='cc-section'>{bar}<p class='pj-empty'>" + \
            ("Gerade keine Zusammenfassung vorbereitet." if de else "No summary prepared right now.") + "</p></section>"
        return shell(title, "/group", body, extra_css=ARCHIVE_CSS, disclaimer=READING_DISCLAIMER)
    summary = (view.get("summary") or {}).get(lg) or "" if owner else ""
    themes = (view.get("themes") or {}).get(lg) or [] if owner else []
    count = view.get("messages")
    basis = (f"<span class='gv-score'>{count} {'Beiträge gelesen' if de else 'posts read'}</span>" if count else "")
    head = (f"<section class='cc-section wb-card'><div class='gv-mood'><h3>{'Stimmung der Gruppe' if de else 'Group mood'}</h3>"
            f"{_group_lean(view.get('mood'), de)}{basis}</div>"
            + (f"<p class='gv-sum'>{_safe(summary)}</p>" if owner else "<p class='wb-soft'>"
               + ("Namen, Thesen und Beträge aus der Gruppe sieht nur der Betreiber." if de else
                  "Names, theses and amounts from the group are shown to the owner only.") + "</p>")
            + (f"<h3>{'Wie die Gruppe gerade denkt' if de else 'How the group thinks right now'}</h3><ul class='gv-themes'>"
               + "".join(f"<li>{_safe(t)}</li>" for t in themes) + "</ul>" if themes else "") + "</section>")
    coins = []
    for c in view.get("coins") or []:
        score = f"<span class='gv-score'>{'Interesse' if de else 'Interest'} {c['interest']}/10</span>" if c.get("interest") is not None else ""
        who = f"<p class='wb-soft'>{'Genannt von' if de else 'Named by'} {_safe(c['who'])} · {_board_stamp(c['last'])}</p>" if c.get("who") and owner else ""
        note = f"<p class='wb-p'>{_safe(c['note'][lg])}</p>" if owner else ""
        coins.append(f"<article class='wb-card'><div class='wb-head'><h3>{_safe(c['coin'])}</h3>{score}</div>"
                     f"<p class='wb-p'>{_group_lean(c['lean'], de)}</p>{note}{who}</article>")
    voices = []
    for v in (view.get("voices") or []) if owner else []:
        voices.append(f"<article class='wb-card'><div class='wb-head'><h3>{_safe(v['name'])}</h3>"
                      f"<span class='wb-price'>{_board_stamp(v['last'])}</span></div>"
                      f"<p class='wb-p'>{_group_lean(v['lean'], de)}</p><p class='wb-p'>{_safe(v['note'][lg])}</p></article>")
    extra = []
    for sec in (view.get("sections") or []) if owner else []:  # extra sections a local job adds (Uzi 16.12.2026)
        stamp = f"<span class='wb-price'>{_board_stamp(sec['last'])}</span>" if sec.get("last") else ""
        lists = "".join((f"<h3>{_safe(sec[key + '_title'][lg])}</h3>" if sec[key + "_title"][lg] else "")
                        + "<ul class='gv-themes'>" + "".join(f"<li>{_safe(i)}</li>" for i in sec[key][lg]) + "</ul>"
                        for key in ("items", "more") if sec[key][lg])
        extra.append(f"<section class='cc-section wb-card'><div class='wb-head'><h2>{_safe(sec['title'][lg])}</h2>{stamp}</div>"
                     + (f"<p class='wb-p'>{_group_lean(sec['lean'], de)}</p>" if sec.get("lean") else "")
                     + (f"<p class='gv-sum'>{_safe(sec['text'][lg])}</p>" if sec["text"][lg] else "") + lists + "</section>")
    old = _old_note(view["built"], 2 * 3600 * (every or 12), de)
    body = (_hero(title, intro) + old + f"<section class='cc-section'>{bar}</section>{head}" + "".join(extra)
            + (f"<section class='cc-section'><h2>{'Aktuelle Coins' if de else 'Current coins'}</h2><div class='wb-grid'>{''.join(coins)}</div></section>" if coins else "")
            + (f"<section class='cc-section'><h2>{'Stimmen' if de else 'Voices'}</h2><div class='wb-grid'>{''.join(voices)}</div></section>" if voices else ""))
    return shell(title, "/group", body, extra_css=ARCHIVE_CSS, disclaimer=READING_DISCLAIMER)


def guide_page(lang: str | None) -> str:
    """Guide to the chart layouts in English or German (Uzi 28.11.2026); open like the chart, no script."""
    from src.dashboard.layout_guide import guide_body

    de = lang == "de"
    return shell("Layout-Anleitung" if de else "Layout guide", "/guide", guide_body("de" if de else "en"), extra_css=JOURNAL_CSS)


def live_page(status: Mapping[str, Any] | None, now: Any = None) -> str:
    """The real-money test account: value, change since start, position, today's trades. Read from a small
    status file the live trader writes; no keys, no order ids, nothing that could move money."""
    from datetime import datetime, timezone

    now = now or datetime.now(timezone.utc)
    tfs = _live_timeframes(status)
    tf_text = " and ".join(tfs)
    body = _hero("Live account", f"TIM trades its {tf_text} paper plans on a small real-money futures account (BTC perpetual), "
                 "automatically, with hard limits: at most 1 $ risk per trade including costs, 3 $ loss per day, 3 trades per day.")
    if not status or status.get("schema") != "tim-live-status/1":
        body += "<section class='cc-section'><p class='pj-empty'>No live data right now.</p></section>"
        return shell("Live account", "/live", body, extra_css=JOURNAL_CSS, disclaimer=LIVE_DISCLAIMER)
    eq, start = status.get("equity_usd"), status.get("start_equity_usd")
    change = eq - start if isinstance(eq, (int, float)) and isinstance(start, (int, float)) else None
    pct = f"{change / start * 100:+.2f} %" if change is not None and start else "–"
    updated = _time(status.get("updated_at"))
    stale = updated is None or (now - updated).total_seconds() > LIVE_STALE_MINUTES * 60
    pos = status.get("position") if isinstance(status.get("position"), Mapping) else None
    if pos:
        side = str(pos.get("side") or "").upper()
        pos_text = f"<strong>{_safe(side)}</strong>"
        pos_note = f"{pos.get('size_btc')} BTC at {_price(pos.get('entry'))}"
    else:
        pos_text, pos_note = "<strong>none</strong>", f"flat, waiting for a fresh {tf_text} plan"
    # M1.1: the status file has no deposits or withdrawals, so an empty, stopped account proves neither a loss nor a
    # withdrawal. Less than the 1 $ risk of a single trade counts as empty.
    ended = bool(status.get("stopped")) and isinstance(eq, (int, float)) and 0 <= eq < 1 and not pos
    if ended:
        change, pct = None, "result unknown: the balance does not show whether money was lost or taken out"
        pos_note = "the test has ended"
    if status.get("stopped"):
        auto, auto_note = ("ended", "the real-money test is over") if ended else ("stopped", "emergency stop is set")
    elif status.get("auto_active"):
        auto, auto_note = "running", f"trades new {tf_text} plans automatically"
    else:
        auto, auto_note = "paused", "no valid release"
    tiles = (
        ("Account value", f"<strong>{_safe(_usd(eq))}</strong>", f"{status.get('venue') or ''} · {status.get('symbol') or ''}"),
        ("Since start", f"<strong class='{_tone(change)}'>{_safe(f'{change:+.2f} $' if change is not None else 'Test ended' if ended else '–')}</strong>",
         f"{pct} · start {_usd(start)} on {_when(status.get('start_at'))}"),
        ("Position", pos_text, pos_note),
        ("Trades today", f"<strong>{int(status.get('trades_today') or 0)}</strong>", f"{int(status.get('open_orders') or 0)} open orders"),
        ("Automatic trading", f"<strong>{_safe(auto)}</strong>", auto_note),
    )
    kpis = "<div class='pj-kpis'>" + "".join(
        f"<div class='pj-kpi'><span>{label}</span>{value}<small>{_safe(note)}</small></div>" for label, value, note in tiles) + "</div>"
    note = (f"Updated {_when(status.get('updated_at'))} (Central European time)."
            + (" The data is older than expected; the Mac or the status job may be down." if stale else ""))
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Real money</p>"
             f"<h2>Account now</h2><p class='cc-section__note'>{_safe(note)} "
             "The trades follow the " + " and ".join(f"<a href='{LIVE_JOURNAL_LINK[tf]}'>{tf} paper journal</a>" for tf in tfs)
             + ".</p></div></div>"
             f"{kpis}</section>")
    return shell("Live account", "/live", body, extra_css=JOURNAL_CSS, disclaimer=LIVE_DISCLAIMER)
