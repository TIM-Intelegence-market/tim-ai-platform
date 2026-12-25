# Krypto-Datenquellen ohne Schlüssel: Funding, Open Interest, Liquidationen

Stand 25.12.2026. „Ohne Schlüssel“ heißt: abrufbar ohne Konto, API-Schlüssel und Bezahlung. Was TIM selbst sammelt,
steht in [EIGENE_MARKTDATEN.md](EIGENE_MARKTDATEN.md). Diese Seite hilft bei der Frage, was sich von außen nachholen lässt.

Die Vorlage schrieb ein Nachtlauf mit einem Gratis-Modell. Die mit **gemessen** markierten Angaben wurden am 25.12.2026
mit je wenigen öffentlichen Abrufen für BTC selbst geprüft, die mit **Doku** in der verlinkten Anbieter-Doku nachgelesen.

## Kurzfassung

- **Funding:** lange Historie frei bei Binance (ab 10.09.2019), Deribit (ab Frühjahr 2019), Bybit (ab 25.03.2020) und
  Hyperliquid (ab 12.05.2023). OKX liefert nur rund drei Monate.
- **Open Interest:** lange Historie nur bei Bybit (täglich ab 05.08.2020), im Binance-Archiv (ab 01.09.2020) und bei OKX
  (täglich ab 01.01.2024). Die Binance-API reicht nur 30 Tage zurück.
- **Liquidationen:** Bei keiner geprüften Börse eine vollständige freie Historie. Man muss selbst mitschreiben; das tut TIM
  für Binance und Bybit.

## Funding

| Quelle | Älteste Daten BTC | Raster | Beleg |
|---|---|---|---|
| Binance `GET /fapi/v1/fundingRate` | 10.09.2019 | je Abrechnung | gemessen |
| Deribit `public/get_funding_rate_history` | 15.05.2019 vorhanden, 01.04.2019 leer | stündlich | gemessen |
| Bybit `GET /v5/market/funding/history` | 25.03.2020 | je Abrechnung | gemessen |
| Hyperliquid `POST /info`, `fundingHistory` | 12.05.2023 | stündlich, 500 je Seite | gemessen |
| OKX `GET /api/v5/public/funding-rate-history` | 22.09.2026 (282 Einträge) | je Abrechnung | gemessen |

Vor einem Vergleich auf Rate je Stunde umrechnen: Die Abrechnungsabstände sind je Börse und Symbol verschieden.

## Open Interest

| Quelle | Älteste Daten BTC | Raster | Beleg |
|---|---|---|---|
| Bybit `GET /v5/market/open-interest` | 05.08.2020 | 1 Tag gemessen | gemessen |
| Binance-Archiv `data.binance.vision`, `metrics` | 01.09.2020 (31.08. fehlt) | Tagesdateien | gemessen |
| OKX `GET /api/v5/rubik/stat/contracts/open-interest-history` | 01.01.2024 (1 Tag); sonst höchstens 1.440 Punkte | 5 min bis 3 Monate | gemessen, [Doku](https://github.com/okx/ai-builder-openapi-md/blob/github-main/skills/okx-v5-api/docs/okex/en/api/rest/tradingData/openInestVolumeHistory.md) |
| Binance `GET /futures/data/openInterestHist` | 29 Tage gehen, 31 Tage geben Fehler −1130 | 5 min bis 1 Tag | gemessen |
| Hyperliquid `metaAndAssetCtxs` | nur aktueller Wert | – | gemessen |

**Falle beim Vergleich:** Bybit meldet `openInterest` für beide Seiten und `singleOpenInterest` für eine (gemessen: genau
doppelt so groß). Ob andere Börsen eine oder beide Seiten zählen, vorher klären.

## Liquidationen (nur live)

| Quelle | Was ankommt | Beleg |
|---|---|---|
| Bybit `allLiquidation.{symbol}` | laut Bybit alle Liquidationen, alle 500 ms | [Doku](https://bybit-exchange.github.io/docs/v5/websocket/public/all-liquidation) |
| Binance `<symbol>@forceOrder`, `!forceOrder@arr` | je Symbol nur die größte Liquidation pro Sekunde, also unvollständig | [Doku](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/All-Market-Liquidation-Order-Streams) |
| OKX `liquidation-orders` | laut OKX nicht die Gesamtzahl | [Doku](https://github.com/okx/ai-builder-openapi-md/blob/github-main/skills/okx-v5-api/docs/us/en/api/ws/public_channel/liquidationOrders.md) |

Der frühere Binance-Abruf `/fapi/v1/allForceOrders` ist weg (gemessen: 404). Summen aus Binance und OKX daher immer
„beobachtete Liquidationen“ nennen, nie „alle“.

## Nutzungsregeln

- **Binance-Archiv:** Lizenz CC BY-NC-SA 4.0, also nicht für kommerzielle Zwecke; für eigenes Trading gibt es eine
  Zusatzerlaubnis ([Bedingungen](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md), Fassung 21.12.2026).
- Bybit, OKX, Deribit, Hyperliquid: Bedingungen **nicht geprüft**. Vor einer Weitergabe von Daten nachlesen.

## Korrigiert gegenüber dem Nachtbericht

- Deribit-Funding galt dort als unsicher (nur 31 Tage gesehen); tatsächlich reicht es bis 2019.
- Bybit-Liquidationen galten dort als unvollständig; Bybit beschreibt den Strom als vollständig.

## Nicht geprüft

Andere Münzen als BTC, weitere Börsen, Abruflimits, Lücken innerhalb der Historien.
