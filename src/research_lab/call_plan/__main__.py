"""CALLPLAN-1 command line (paper only; never places an order).

    python -m src.research_lab.call_plan plan --coin NEAR --side LONG [--entry X --stop Y --target Z] [--source TEXT]
    python -m src.research_lab.call_plan from-calls --calls PATH [--since-hours 48]
    python -m src.research_lab.call_plan settle
    python -m src.research_lab.call_plan report

``plan`` builds TIM's plan for one call and prints the card. ``from-calls`` reads a calls file (the local export of
the community reader: ``{"calls": [{"message_id", "posted_at", "guidance": {"symbol", "bias", "levels"}}]}``), keeps
altcoin calls with a clear direction that are new and not in the log yet, and plans each coin OpenMarket knows.
``settle`` plays open plans on the 1h candles after them. ``--log`` defaults to the local TIM support folder; the log
never goes to GitHub. Set ``TIM_OPENMARKET_SECRET_PROVIDER`` as for the other OpenMarket tools.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from src.market_data.providers.openmarket.errors import OpenMarketError
from src.research_lab.call_plan import engine
from src.research_lab.ki_filter.decide import append_log, read_log

DEFAULT_LOG = Path.home() / "Library/Application Support/TIM/call_plan/call_plan_log.jsonl"

# Not altcoins (BTC, gold) or words the community reader mistook for a coin.
SKIP = frozenset({"BTC", "XBT", "BITCOIN", "XAU", "XAG", "GOLD", "PAXG", "XAUT", "SPX", "SPCX",
                  "OFF", "STARTS", "IMBALS", "ENTRYS", "RETEST", "SIDE", "ONCE", "BIG", "SET", "LTF", "HTF",
                  "BIAS", "UNTIL", "SMALL", "LONG", "SHORT", "SL", "TP", "THE", "AND"})
ALIAS = {"SOLANA": "SOL", "ETHEREUM": "ETH", "HYPERLIQUID": "HYPE"}
MAX_LEVEL_GAP = 0.5  # author levels more than 50 % away from the price are treated as unreadable


def _epoch(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def calls_from_file(path: Path, since: float, seen: set[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Altcoin calls with LONG/SHORT from ``path`` posted after ``since``; second value: why others were left out."""
    data = json.loads(path.read_text(encoding="utf-8"))
    out, skipped = [], []
    for raw in data.get("calls", []):
        g = raw.get("guidance") or {}
        mid = str(raw.get("message_id", ""))
        posted = _epoch(raw.get("posted_at"))
        if posted is None or posted < since or f"extern:{mid}" in seen:
            continue
        coin = ALIAS.get(str(g.get("symbol") or "").upper(), str(g.get("symbol") or "").upper())
        side = g.get("bias")
        if not coin or coin in SKIP:
            skipped.append(f"{mid}: kein Altcoin ({coin or '?'})")
            continue
        if side not in engine.SIDES or g.get("direction_withdrawn"):
            skipped.append(f"{mid}: keine klare Richtung")
            continue
        levels: dict[str, float] = {}
        for lv in g.get("levels") or []:
            role = {"LEVEL": "entry", "STOP": "stop", "TARGET": "target"}.get(lv.get("role"))
            if role and role not in levels and not lv.get("ambiguous"):
                try:
                    levels[role] = float(lv["value"])
                except (KeyError, TypeError, ValueError):
                    pass
        out.append({"coin": coin, "side": side, "source": f"extern:{mid}", "posted_at": raw.get("posted_at"),
                    "author": raw.get("author"), **levels})
    return out, skipped


def _sane_levels(call: dict[str, Any], market: dict[str, Any]) -> dict[str, Any]:
    price = market["c1h"][-1]["c"] if market.get("c1h") else (market["c4h"][-1]["c"] if market.get("c4h") else None)
    clean = dict(call)
    for key in ("entry", "stop", "target"):
        value = clean.get(key)
        if value is not None and (price is None or abs(value / price - 1) > MAX_LEVEL_GAP):
            clean[key] = None
    return clean


def _append(log: Path, record: dict[str, Any]) -> None:
    append_log(log, record, read_log(log))


def plan_one(call: dict[str, Any], log: Path, *, dry_run: bool = False) -> dict[str, Any] | None:
    from src.research_lab.call_plan import fetch

    try:
        market = fetch.market(call["coin"])
    except fetch.UnknownSymbol as exc:
        print(f"{call['coin']}: OpenMarket kennt {exc} nicht, übersprungen", file=sys.stderr)
        return None
    except OpenMarketError as exc:
        print(f"{call['coin']}: OpenMarket-Fehler {exc.kind.value}, übersprungen", file=sys.stderr)
        return None
    record = engine.make_record(_sane_levels(call, market), market)
    if call.get("author"):
        record["author"] = call["author"]
    if not dry_run:
        _append(log, record)
    print(engine.card(record))
    print()
    return record


def settle(log: Path, *, dry_run: bool = False) -> list[dict[str, Any]]:
    from src.research_lab.call_plan import fetch

    records = read_log(log)
    done = {r["id"] for r in records if r.get("kind") == "result"}
    out = []
    for rec in records:
        if rec.get("kind") != "plan" or rec["id"] in done:
            continue
        market = fetch.market(rec["symbol"])
        outcome = engine.play(rec, market["c1h"])
        if outcome is None:
            continue
        result = {"schema": rec["schema"], "rule": rec["rule"], "kind": "result", "id": rec["id"],
                  "settled": int(time.time()), "outcome": outcome}
        if not dry_run:
            _append(log, result)
        out.append(result)
        print(f"{rec['symbol']} {rec['side']}: {outcome['result']} {outcome.get('r', '')}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.research_lab.call_plan")
    parser.add_argument("command", choices=("plan", "from-calls", "settle", "report"))
    parser.add_argument("--coin")
    parser.add_argument("--side", choices=engine.SIDES)
    parser.add_argument("--entry", type=float)
    parser.add_argument("--stop", type=float)
    parser.add_argument("--target", type=float)
    parser.add_argument("--source", default="manuell")
    parser.add_argument("--calls", type=Path)
    parser.add_argument("--since-hours", type=float, default=48.0)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--dry-run", action="store_true", help="print, write nothing")
    args = parser.parse_args(argv)

    if args.command == "report":
        print(json.dumps(engine.report(read_log(args.log)), ensure_ascii=False, indent=2))
        return 0
    if args.command == "settle":
        settle(args.log, dry_run=args.dry_run)
        return 0
    if args.command == "plan":
        if not args.coin or not args.side:
            parser.error("plan needs --coin and --side")
        call = {"coin": args.coin, "side": args.side, "entry": args.entry, "stop": args.stop, "target": args.target,
                "source": args.source}
        return 0 if plan_one(call, args.log, dry_run=args.dry_run) else 2
    if not args.calls:
        parser.error("from-calls needs --calls")
    seen = {r.get("source") for r in read_log(args.log) if r.get("kind") == "plan"} if args.log.exists() else set()
    calls, skipped = calls_from_file(args.calls, time.time() - args.since_hours * 3600, seen)
    for line in skipped:
        print(f"übersprungen {line}", file=sys.stderr)
    for call in calls:
        plan_one(call, args.log, dry_run=args.dry_run)
    print(f"{len(calls)} Altcoin-Calls geplant, {len(skipped)} übersprungen", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
