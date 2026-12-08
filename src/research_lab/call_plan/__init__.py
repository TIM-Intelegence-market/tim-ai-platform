"""Call-Planer: TIM's own paper plan for an external coin call (paper only, never an order).

An external call is a coin plus a direction, optionally with the author's entry, stop and target. The planner reads
market data for that coin from OpenMarket (4h and 1h candles, buy/sell volume per hour, open interest, funding,
volume profile), builds its own plan in Uzi's style (zone from the day, stop where the idea is wrong, target at the
next zone, at least 1.5 R) and says in one word whether the call carries from TIM's point of view
(``traegt`` / ``gemischt`` / ``traegt_nicht``). Each plan is appended to a local JSONL log and later settled on the
1h candles after it (fees counted, stop first when stop and target fall into the same candle).

Sources are named neutrally (``source`` free text); group, author and channel names never go into this repository.
All thresholds are written down before the first result and are not tuned while the run counts.
"""

RULE = "CALLPLAN-1"
SCHEMA = 1
