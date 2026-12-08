"""Study S48: price impact and absorption on the fetched training days (exploration).

    python scripts/research_lab_s48.py [--root data/research_lab/aggtrades] [--out docs/research_lab/reports]

Reads the per-minute ``agg/`` and ``px/`` files that ``scripts/research_lab_s2.py fetch`` writes. Days from 2023 on
(validation and holdout) are refused. Writes s48_report.json and prints it.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.research_lab.studies.s48_price_impact import load_day, run  # noqa: E402

LAST_TRAIN_DAY = date(2022, 12, 31)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("data/research_lab/aggtrades"))
    parser.add_argument("--out", type=Path, default=Path("docs/research_lab/reports"))
    args = parser.parse_args()
    days = []
    for agg in sorted((args.root / "agg").glob("BTCUSDT-*.csv")):
        day = date.fromisoformat(agg.stem.split("-", 1)[1])
        if day > LAST_TRAIN_DAY:
            raise SystemExit(f"{day}: outside the training section, refused")
        days.append(load_day(agg, args.root / "px" / agg.name))
    report = run(days)
    report["first_day"], report["last_day"] = days[0].day, days[-1].day
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "s48_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
