"""S46 - Bestaetigung der besten S45-Regel auf 2024 (eine einzige Hypothese, einmal).

Rules: ``docs/research_lab/studien/S46_BESTAETIGUNG_WOCHENZONE_PRAEREGISTRIERUNG.md``. Regel unveraendert aus S45/1.0:
``WOCHE_HL|LIMIT_ZONE|ALLE`` (Durchbruch mit Volumen durch Vorwochen-Hoch/-Tief, Limit an der Zone). Pure Python.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s42 import TRAIN, VALID, Market
from src.research_lab.studies.s44 import daily_closes, summary
from src.research_lab.studies.s45 import costs, run

VERSION = "S46/1.0"
RULE = "WOCHE_HL|LIMIT_ZONE|ALLE"
MIN_N = 20


def verdict(v: dict[str, Any]) -> bool:
    return bool(v["n"] >= MIN_N and v.get("net_mean_r", -1) > 0 and v.get("net_mean_r_2x_kosten", -1) > 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("check2024",))
    ap.add_argument("--daten", required=True)
    ap.add_argument("--funding", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    m = Market(a.daten, TRAIN[0], VALID[1])
    funding = Funding(a.funding, "BTCUSDT", TRAIN[0], VALID[1])
    trades = [costs(t, funding) for t in run(m, RULE, VALID, daily_closes(m))]
    v = summary(trades)
    v["passed"] = verdict(v)
    res = {"studie": "S46", "version": VERSION, "regel": RULE, "phase": a.phase, "fehlende_tage": m.missing_days, "ergebnis": v}
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    Path(a.out).with_suffix(".trades.json").write_text(json.dumps(trades, default=str))
    print(json.dumps(res, default=str)[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
