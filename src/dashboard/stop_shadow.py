"""Shadow next to the SHORT (15m) plan journal: the same fills with a tighter and a wider stop (paper only).

Uzi, 07.12.2026 ("Go r3"): TIM lets two variants of one rule run along on paper. The 15m journal loses
its money at the first stop (flat 1 % behind the entry), so the rule that is varied is the stop distance.
The evaluation rule is frozen before the first trade: docs/research_lab/studien/STOP_SCHATTEN_15M_REGEL.md.

Three lines per filled 15m trade, all followed by the journal's own functions (``plan_journal.evaluate``
and ``judge_trades``), so stop, targets, invalidation, timeout and costs are booked exactly like there:

- ``BASIS``: the journal's stop. The control, and the check of this replay against the journal.
- ``STOP_ENG``: stop at 2/3 of the distance.
- ``STOP_WEIT``: stop at 3/2 of the distance.

Entry, fill minute and target prices stay those of the journal. R is each line's own risk (same money
at risk per trade), so a wider stop means a smaller position and smaller R at the same target price.

One known difference to the journal, the same for all three lines: the shadow has no chart model. TIM's
"SICHERN" verdict before target 1 therefore only knows the safety net (FALLBACK_HOURS in the trade or
FALLBACK_MFE_R of open profit seen); break-even after target 1 and the swing trail work as in the journal.
That is why the variants are compared with ``BASIS`` and not with the journal itself.

- Prospective: only trades filled at or after ``started_at`` (written once, on the first run).
- Resumable: every line keeps its own cursor; a missing minute is noted as ``data_gap`` and the trade
  is left out of the verdict.
- No look-ahead: only closed candles; a stop moved at a 15m close is in force from the next minute.

It reads the journal and never writes it. Nothing here trades or changes a rule.
"""
from __future__ import annotations

import json
import os
import random
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SCHEMA = "tim_stop_shadow/1"
DEFAULT_PATH = Path("data/journal/tim_stop_shadow_short.json")
RULE_DOC = "docs/research_lab/studien/STOP_SCHATTEN_15M_REGEL.md"
BASIS = "BASIS"
FACTORS = {BASIS: 1.0, "STOP_ENG": 2.0 / 3.0, "STOP_WEIT": 1.5}
VARIANTS = tuple(name for name in FACTORS if name != BASIS)
LOOKS = (40, 80)  # complete trades at the verdict and at the one follow-up
BAND = 0.9875  # two-sided; Bonferroni for 2 variants x 2 looks at 5 %
DRAWS = 10_000
SEED = 20261207
MIN_DAYS = 10  # fewer UTC days of fills in the sample: no verdict from a bootstrap over days
BAR = timedelta(minutes=15)
MAX_TRADES = 160  # journal trades followed at most: the state file and the work per run stay bounded
_RUNNING = threading.Lock()  # one run at a time: a slow run is skipped by the next one, never doubled
NEEDED = ("id", "direction", "entry", "stop", "targets", "filled_at")
COPIED = ("direction", "entry", "fill_price", "targets", "instrument", "timeframe", "symbol", "invalidation_level",
          "invalidation_side", "max_hold_hours", "stop_rule", "created_at", "filled_at")


def _time(value: Any) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def load(path: Path) -> dict[str, Any] | None:
    """The saved state; None only when the file does not exist. A file that is there but unreadable raises:
    a read error must never restart the study and overwrite its verdicts."""
    path = Path(path)
    if not path.exists():
        return None
    state = json.loads(path.read_text())
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        raise ValueError(f"{path.name}: not a {SCHEMA} file")
    return state


def load_or_none(path: Path) -> dict[str, Any] | None:
    """For the weekly report: an unreadable file is shown as missing there, never rewritten."""
    try:
        return load(path)
    except (OSError, ValueError):
        return None


def _save(state: Mapping[str, Any], path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=1, default=str))
    os.replace(temporary, path)


def variant_stop(entry: Mapping[str, Any], factor: float) -> float:
    """The journal's stop moved to ``factor`` times its distance from the entry."""
    base, stop = float(entry["entry"]), float(entry["stop"])
    return round(base + (stop - base) * factor, 8)


def _start(entry: Mapping[str, Any], name: str, minutes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One line of a freshly filled journal trade. The fill minute is handled here like in the journal:
    in that candle only the stop can trigger."""
    from src.dashboard.plan_journal import FILLED, _close

    filled = _time(entry["filled_at"])
    line = {key: entry[key] for key in COPIED if key in entry}
    line.update(id=f"{entry['id']}:{name}", base_id=str(entry["id"]), variant=name, status=FILLED, tp_hits=[],
                stop=variant_stop(entry, FACTORS[name]), evaluated_through=_iso(filled + timedelta(minutes=1)))
    candle = next((c for c in minutes if c["open_time"] == filled), None)
    if candle is None:
        line["data_gap"] = f"Einstiegsminute {_iso(filled)} fehlt"
        return line
    long = line["direction"] == "LONG"
    if (candle["low"] <= line["stop"]) if long else (candle["high"] >= line["stop"]):
        _close(line, candle["close_time"], line["stop"], "STOP")
        line["evaluated_through"] = line["closed_at"]
    return line


def _groups(state: Mapping[str, Any]) -> list[dict[str, dict[str, Any]]]:
    """Per journal trade its lines by name, oldest fill first."""
    by_base: dict[str, dict[str, dict[str, Any]]] = {}
    for line in state.get("entries") or []:
        by_base.setdefault(line["base_id"], {})[line["variant"]] = line
    return sorted(by_base.values(), key=lambda lines: (str(lines[BASIS]["filled_at"]), lines[BASIS]["base_id"]))


def countable(state: Mapping[str, Any]) -> list[dict[str, dict[str, Any]]]:
    """Trades in fill order without a data gap in any line and not excluded in the journal, open or closed."""
    excluded = set(state.get("excluded") or [])
    return [lines for lines in _groups(state)
            if lines[BASIS]["base_id"] not in excluded and not any(line.get("data_gap") for line in lines.values())]


def _done(lines: Mapping[str, Mapping[str, Any]]) -> bool:
    return all(line.get("status") == "CLOSED" for line in lines.values())


def complete(state: Mapping[str, Any]) -> list[dict[str, dict[str, Any]]]:
    """Countable trades whose three lines are closed (the progress number of the report)."""
    return [lines for lines in countable(state) if _done(lines)]


def sample(state: Mapping[str, Any], trades: int) -> list[dict[str, dict[str, Any]]] | None:
    """The first ``trades`` countable trades by fill time, once all of them are closed; None before.

    Not "the first that finished": an older trade that is still open keeps its place, so a line that
    lives long (a wide stop, a trailed runner) cannot be pushed out by younger, faster trades."""
    first = countable(state)[:trades]
    return first if len(first) == trades and all(_done(lines) for lines in first) else None


def _stress(line: Mapping[str, Any]) -> float:
    """Net R with every cost doubled."""
    return float(line["gross_r"]) - 2.0 * (float(line["fee_r"]) + float(line["slippage_r"]))


def _band(clusters: Sequence[Sequence[float]]) -> tuple[float, float]:
    """Bootstrap band of the mean difference per trade; whole UTC days of fills are drawn together."""
    rng = random.Random(SEED)
    means = []
    for _ in range(DRAWS):
        drawn = [clusters[rng.randrange(len(clusters))] for _ in clusters]
        means.append(sum(sum(day) for day in drawn) / sum(len(day) for day in drawn))
    means.sort()
    tail = (1.0 - BAND) / 2.0
    return means[int(tail * DRAWS)], means[min(DRAWS - 1, int((1.0 - tail) * DRAWS))]


def verdict(state: Mapping[str, Any], trades: int) -> dict[str, Any] | None:
    """The frozen verdict on the first ``trades`` countable trades; None until all of them are closed."""
    rows = sample(state, trades)
    if rows is None:
        return None
    out: dict[str, Any] = {"trades": trades, "first_fill": rows[0][BASIS]["filled_at"], "last_fill": rows[-1][BASIS]["filled_at"],
                           "band": BAND, "draws": DRAWS, "seed": SEED, "base_ids": [lines[BASIS]["base_id"] for lines in rows],
                           "basis_mean_r": round(sum(float(lines[BASIS]["net_r"]) for lines in rows) / trades, 4)}
    for name in VARIANTS:
        days: dict[str, list[float]] = {}
        for lines in rows:
            days.setdefault(str(lines[BASIS]["filled_at"])[:10], []).append(float(lines[name]["net_r"]) - float(lines[BASIS]["net_r"]))
        mean = sum(sum(day) for day in days.values()) / trades
        stress = sum(_stress(lines[name]) - _stress(lines[BASIS]) for lines in rows) / trades
        low, high = _band(list(days.values()))
        if len(days) < MIN_DAYS:
            result = "ZU_WENIG_TAGE"
        else:
            result = "BESSER" if low > 0 and stress > 0 else "SCHLECHTER" if high < 0 else "NICHT_BELEGT"
        out[name] = {"mean_diff_r": round(mean, 4), "band_low": round(low, 4), "band_high": round(high, 4),
                     "stress_mean_diff_r": round(stress, 4), "days": len(days), "result": result}
    return out


def summary(state: Mapping[str, Any]) -> dict[str, Any]:
    """Progress only until a verdict exists: no interim differences, so nobody decides on a glance."""
    groups, finished = _groups(state), complete(state)
    journal = state.get("journal") or {}
    checked = [lines[BASIS] for lines in finished
               if journal.get(lines[BASIS]["base_id"], {}).get("status") == "CLOSED" and journal[lines[BASIS]["base_id"]].get("net_r") is not None]
    return {"trades": len(groups), "complete": len(finished), "target": LOOKS[0], "follow_up": LOOKS[1],
            "open": sum(1 for lines in groups if not _done(lines)),
            "data_gaps": sum(1 for lines in groups if any(line.get("data_gap") for line in lines.values())),
            "data_gaps_by_line": {name: sum(1 for lines in groups if lines[name].get("data_gap")) for name in FACTORS},
            "excluded": len(state.get("excluded") or []), "skipped": len(state.get("skipped") or []),
            "ended": str(LOOKS[-1]) in (state.get("verdicts") or {}) or len(groups) >= MAX_TRADES,
            # Replay check: BASIS against the journal's own booking of the same trades.
            "basis_minus_journal_r": round(sum(float(line["net_r"]) - float(journal[line["base_id"]]["net_r"]) for line in checked), 3),
            "basis_checked": len(checked), "verdicts": state.get("verdicts") or {}, "checked_at": state.get("checked_at")}


def _bar_open(moment: datetime) -> datetime:
    """Open time of the 15m bar that ``moment`` lies in."""
    return moment.replace(minute=moment.minute // 15 * 15, second=0, microsecond=0)


def _mark_gaps(state: dict[str, Any], cursors: Mapping[str, str], minutes: Sequence[Mapping[str, Any]]) -> None:
    """Every minute a line was followed on in this run must be there: from its cursor before the run up to
    its close (or the end of the data). ``plan_journal.evaluate`` only looks at the first minute and allows
    one missing there; a hole anywhere marks the line, and the trade leaves the sample."""
    step = timedelta(minutes=1)
    for line in state["entries"]:
        if line["id"] not in cursors or line.get("data_gap"):
            continue
        start = _time(cursors[line["id"]])
        end = _time(line["closed_at"]) if line.get("status") == "CLOSED" else None
        expected = start
        for candle in minutes:
            if candle["open_time"] < start or (end is not None and candle["open_time"] >= end):
                continue
            if candle["open_time"] != expected:
                line["data_gap"] = f"1m-Kerzen fehlen zwischen {_iso(expected)} und {_iso(candle['open_time'])}"
                break
            expected += step
        else:
            if end is not None and expected < end:
                line["data_gap"] = f"1m-Kerzen fehlen zwischen {_iso(expected)} und {_iso(end)}"


def update(path: Path, journal_path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]],
           now: datetime | None = None) -> dict[str, Any]:
    """One step: start the three lines of newly filled journal trades, follow every open line, save the view.

    Skipped (``{"busy": True}``, nothing read or written) while an earlier run is still going."""
    if not _RUNNING.acquire(blocking=False):
        return {"busy": True}
    try:
        return _update(path, journal_path, series, now)
    finally:
        _RUNNING.release()


def _update(path: Path, journal_path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]],
            now: datetime | None = None) -> dict[str, Any]:
    from src.dashboard.chart_model import analytical_series, clean_candles
    from src.dashboard.plan_journal import HORIZONS, evaluate, judge_trades, load_view

    now = now or datetime.now(timezone.utc)
    state = load(path) or {"schema": SCHEMA, "started_at": _iso(now), "source": Path(journal_path).name, "rule": RULE_DOC,
                           "factors": FACTORS, "entries": [], "journal": {}, "excluded": [], "skipped": [], "verdicts": {}}
    journal = load_view(Path(journal_path))
    if journal.get("blocked"):
        return state
    timeframe = HORIZONS["SHORT"]
    series = analytical_series(series, now)
    minutes = clean_candles(series.get("1m") or [], "1m")
    closes = clean_candles(series.get(timeframe) or [], timeframe)
    started = _time(state["started_at"])
    known = {line["base_id"] for line in state["entries"]}
    # After the follow-up the trial is over: no new trades. The same at MAX_TRADES, whatever the verdicts.
    ended = str(LOOKS[-1]) in state["verdicts"] or len(known) >= MAX_TRADES
    for entry in journal.get("entries") or []:
        key = str(entry.get("id"))
        view = {"status": entry.get("status"), "exit_reason": entry.get("exit_reason"), "net_r": entry.get("net_r")}
        if key in known:
            state["journal"][key] = view
            if entry.get("excluded") and key not in state["excluded"]:
                state["excluded"].append(key)
            continue
        if ended or len(known) >= MAX_TRADES or not entry.get("filled_at") or str(entry.get("timeframe") or timeframe) != timeframe:
            continue
        if key in state["excluded"] or key in state.setdefault("skipped", []):
            continue
        try:
            if _time(entry["filled_at"]) < started:
                continue
            usable = all(entry.get(field) is not None for field in NEEDED) and len(entry["targets"]) == 3
        except (TypeError, ValueError):
            usable = False
        if entry.get("excluded"):
            state["excluded"].append(key)  # excluded before the shadow saw it: counted, never followed
        elif not usable:
            state["skipped"].append(key)  # a field is missing: counted, the other trades go on
        else:
            state["entries"].extend(_start(entry, name, minutes) for name in FACTORS)
            state["journal"][key] = view
            known.add(key)
    cursors = {line["id"]: line["evaluated_through"] for line in state["entries"] if line.get("status") == "FILLED"}
    # Close by close: follow the minutes up to a 15m close, then judge at that close (safety net, break-even,
    # swing trail; no chart model). After an outage every missed close is judged in order, none is skipped.
    last = _time(state.get("last_close") or state["started_at"])
    expected = _bar_open(last + timedelta(seconds=1))  # open of the next 15m bar that has to be judged
    missing: list[datetime] = []
    for index, close in enumerate(closes):
        if close["close_time"] <= last or close["close_time"] > now:
            continue
        while expected < close["open_time"]:
            missing.append(expected + BAR)  # a 15m close that never came: no judgement happened there
            expected += BAR
        evaluate(state, [m for m in minutes if m["close_time"] <= close["close_time"]], closes, now)
        judge_trades(state, {}, closes[:index + 1])
        state["last_close"] = _iso(close["close_time"])
        expected = close["open_time"] + BAR
    # Never past a 15m close that is not there yet: the minutes of the running bar only, the rest waits.
    evaluate(state, [m for m in minutes if m["open_time"] < expected + BAR], closes, now)
    for line in state["entries"]:
        if line["id"] not in cursors or line.get("data_gap"):
            continue
        end = _time(line["closed_at"]) if line.get("status") == "CLOSED" else None
        skipped = [moment for moment in missing if moment >= _time(cursors[line["id"]]) and (end is None or moment <= end)]
        if skipped:
            line["data_gap"] = f"15m-Schluss {_iso(skipped[0])} fehlt"
    _mark_gaps(state, cursors, minutes)
    for trades in LOOKS:  # written once, never recomputed
        if str(trades) not in state["verdicts"]:
            result = verdict(state, trades)
            if result is not None:
                state["verdicts"][str(trades)] = {**result, "at": _iso(now)}
    state["checked_at"] = _iso(now)
    state["summary"] = summary(state)
    _save(state, Path(path))
    return state
