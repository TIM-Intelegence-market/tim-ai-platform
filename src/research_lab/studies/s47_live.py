"""S47 live: forward paper run of the sniper range setups on live Binance-Perp trades (Uzi 07.12.2026).

Uzi: "danach live test mit aktiver verbesserung". Plan: ``docs/research_lab/studien/S47_LIVE_PAPIER_PLAN.md``.

- ``LiveFootprint`` reads ``/fapi/v1/aggTrades`` by id (no key, gapless while the ids run on) and keeps per UTC day the
  same footprint file as the S42 loader (minute rows with aggressive buy/sell, 30m rows with 0.02 % cells), so the S47
  detectors run unchanged on live data.
- ``step`` (every 5 min) settles open paper trades, then looks at every newly closed 5m bar with the frozen S47b rules
  (range break ends at a close back inside the value area). Setups A, B, C and the baseline.
- Active improvement: every signal is played by the main rule and by two variants fixed before the start
  (``VARIANTS``). Only the main rule counts for the verdict; a variant can replace it only through a new, separately
  counted run after Uzi's word. Nothing here changes a rule by itself.
- Every signal and result goes into a hash-chained log. Paper only: no key, no account, no order. Funding is not counted
  live (shown in the report as a limit).
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.ki_filter.decide import append_log, read_log
from src.research_lab.studies import s47

VERSION = "S47-live/1.1"
SYMBOL = "BTCUSDT"
BIN_FRACTION = 0.0002
M1_MS, M30_MS, DAY_MS = 60_000, 1_800_000, 86_400_000
SETUPS = ("A", "B", "C", "BASE")
VARIANTS: dict[str, dict[str, Any]] = {
    "HAUPT": {"model": "TAKER", "min_stop": 0.002},      # the frozen S47b rule: counts for the verdict
    # limit entry for lower fees (S47b: fees ate the edge). 1.0 had "V1_LIMIT" with the limit at the range edge and
    # 60 s: it never filled in week 1 (0 of 44). 1.1: passive limit one tick better than the last price, 5 min.
    "V1_NAH": {"model": "MAKER", "min_stop": 0.002, "limit": "nah", "wait": 5},
    "V2_WEIT": {"model": "TAKER", "min_stop": 0.004},    # wider minimum stop: fees are a smaller share of 1 R
}
WARMUP_DAYS = 2
START_DAYS_BACK = 1   # first start: yesterday 00:00 UTC (>= 24 h profile, >= 200 bars for the z-scores)
MAX_LAG_MS = 10 * M1_MS      # recorder further behind than this: no new signals (kill switch)
TARGET_N, ABORT_N, ABORT_MEAN = 150, 75, -0.20
Fetch = Callable[[str, Mapping[str, str]], Any]


def rejected(net: list[float]) -> bool:
    """The abort rule of the plan: enough trades, a mean below the limit and even the upper 95 % bound below zero."""
    if len(net) < ABORT_N:
        return False
    mean = statistics.fmean(net)
    return mean < ABORT_MEAN and mean + 1.96 * statistics.stdev(net) / math.sqrt(len(net)) < 0


def stop_rejected(log: Path, records: list[dict[str, Any]], now_ms: int) -> set[str]:
    """Setups that take no new signals. A rejected setup gets one ``abbruch`` line in the log and stays stopped, also when
    a trade still open at that moment ends well. The baseline is the yardstick for A, B and C: it stops with the last one."""
    stopped = {r["setup"] for r in records if r["kind"] == "abbruch"}
    for setup in s47.SETUPS:
        net = [r["trade"]["net_r"] for r in records if r["kind"] == "ergebnis" and r["setup"] == setup
               and r["variant"] == "HAUPT" and "skip" not in r["trade"]]
        if setup not in stopped and rejected(net):
            append_log(log, {"kind": "abbruch", "version": VERSION, "setup": setup, "variant": "HAUPT", "trades": len(net),
                             "netto_mittel_r": statistics.fmean(net), "at_ms": now_ms}, records)
            stopped.add(setup)
    return stopped | {"BASE"} if stopped >= set(s47.SETUPS) else stopped


def _day_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


def _ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def read_live_day(root: Path, d: date) -> dict[str, Any] | None:
    """Same layout as the S42 loader, but only for the live recording (no 2025, nothing before LIVE_FIRST)."""
    if d < s47.LIVE_FIRST:
        raise ValueError(f"{d} is not a live day")
    f = Path(root) / "fp" / SYMBOL / f"{d.isoformat()}.json.gz"
    return json.loads(gzip.decompress(f.read_bytes())) if f.exists() else None


class LiveFootprint:
    """Incremental version of ``s42_daten.footprint_day`` fed by aggTrades ids."""

    def __init__(self, root: Path | str, fetch: Fetch, clock: Callable[[], float] = time.time) -> None:
        self.root, self.fetch, self.clock = Path(root), fetch, clock
        self.days: dict[str, dict[str, Any]] = {}
        self.next_id: int | None = None
        self.last_ms = 0
        self.gaps: list[dict[str, Any]] = []
        self.dirty: set[str] = set()
        state = self.root / "state.json"
        if state.exists():
            st = json.loads(state.read_text())
            self.next_id, self.last_ms, self.gaps = st.get("next_id"), int(st.get("last_ms") or 0), st.get("gaps") or []
            for key in st.get("open_days") or []:
                f = self.root / "fp" / SYMBOL / f"{key}.json.gz"
                if f.exists():
                    fp = json.loads(gzip.decompress(f.read_bytes()))
                    self.days[key] = self._from_file(fp)
                    # a crash between day file and state: the file already holds trades past the state's id
                    if fp.get("next_id") and (self.next_id is None or fp["next_id"] > self.next_id):
                        self.next_id = int(fp["next_id"])

    @staticmethod
    def _from_file(fp: dict[str, Any]) -> dict[str, Any]:
        return {"w": fp["w"], "n": fp.get("trades", 0), "m1": {r[0]: list(r) for r in fp["m1"]},
                "b30": {r[0]: list(r[:7]) + [{int(k): list(v) for k, v in r[7].items()}] for r in fp["b30"]}}

    def start(self) -> None:
        if self.next_id is not None:
            return
        now = int(self.clock() * 1000)
        # Binance searches aggTrades by time only within the last 2 days: start at 00:00 UTC yesterday
        start = _ms(datetime.fromtimestamp(now / 1000, tz=timezone.utc).date() - timedelta(days=START_DAYS_BACK))
        rows = self.fetch("/fapi/v1/aggTrades", {"symbol": SYMBOL, "startTime": str(start),
                                                 "endTime": str(start + 3_600_000 - 1), "limit": "1"})
        if not rows:
            raise ValueError("no aggTrade to start from")
        self.next_id = int(rows[0]["a"])

    def step(self) -> int:
        self.start()
        rows = self.fetch("/fapi/v1/aggTrades", {"symbol": SYMBOL, "fromId": str(self.next_id), "limit": "1000"})
        if not isinstance(rows, list):
            raise TypeError("aggTrades answer is not a list")
        for r in rows:
            self.add(int(r["a"]), int(r["T"]), float(r["p"]), float(r["q"]), r.get("m"))
        return len(rows)

    def add(self, agg_id: int, ms: int, p: float, q: float, maker: Any) -> None:
        if self.next_id is not None and agg_id < self.next_id:
            return
        if self.next_id is not None and agg_id > self.next_id:
            self.gaps.append({"after_id": self.next_id - 1, "resume_id": agg_id, "at_ms": ms})
        self.next_id = agg_id + 1
        self.last_ms = max(self.last_ms, ms)
        if not isinstance(maker, bool):
            return  # unknown side: on neither side (as the chart recorder)
        side = -1 if maker else 1
        key = _day_key(ms)
        day = self.days.get(key)
        if day is None:
            day = self.days[key] = {"w": p * BIN_FRACTION, "n": 0, "m1": {}, "b30": {}}
        day["n"] += 1
        w = day["w"]
        for book, width in ((day["m1"], M1_MS), (day["b30"], M30_MS)):
            k = ms - ms % width
            b = book.get(k)
            if b is None:
                b = [k, p, p, p, p, 0.0, 0.0] + ([{}] if width == M30_MS else [])
                book[k] = b
            else:
                b[2], b[3], b[4] = max(b[2], p), min(b[3], p), p
            b[5 if side == 1 else 6] += q
            if width == M30_MS:
                cell = b[7].setdefault(math.floor(p / w), [0.0, 0.0])
                cell[0 if side == 1 else 1] += q
        self.dirty.add(key)

    def save(self) -> None:
        out = self.root / "fp" / SYMBOL
        out.mkdir(parents=True, exist_ok=True)
        for key in sorted(self.dirty):
            d = self.days[key]
            rows30 = []
            for k in sorted(d["b30"]):
                r = d["b30"][k]
                rows30.append(r[:7] + [{str(i): [round(v[0], 6), round(v[1], 6)] for i, v in sorted(r[7].items())}])
            body = {"version": VERSION, "day": key, "symbol": SYMBOL, "w": d["w"], "trades": d["n"], "outside_day": 0,
                    "next_id": self.next_id,
                    "m1": [d["m1"][k] for k in sorted(d["m1"])], "b30": rows30}
            tmp = out / f"{key}.json.gz.tmp"
            tmp.write_bytes(gzip.compress(json.dumps(body).encode()))
            tmp.replace(out / f"{key}.json.gz")
        self.dirty.clear()
        keep = sorted(self.days)[-2:]   # only today and yesterday stay in memory
        for key in list(self.days):
            if key not in keep:
                del self.days[key]
        st = {"next_id": self.next_id, "last_ms": self.last_ms, "gaps": self.gaps[-200:], "open_days": keep,
              "updated_ms": int(self.clock() * 1000)}
        tmp = self.root / "state.json.tmp"
        tmp.write_text(json.dumps(st))
        tmp.replace(self.root / "state.json")


def _variant_sig(m: s47.Market, sig: dict[str, Any], v: dict[str, Any]) -> dict[str, Any]:
    """V1_NAH: the limit sits one tick on the passive side of the last closed minute before the signal ends."""
    if v.get("limit") != "nah":
        return sig
    j = m.minute(sig["end"]) - 1
    if j < 0 or j >= m.n or not m.mvalid[j]:
        return {**sig, "limit": float("nan")}
    return {**sig, "limit": m.mc[j] - sig["dir"] * s47.TICK}


def _final(t: dict[str, Any], data_end_ms: int) -> bool:
    """A paper trade is final once it is skipped, has no time-exit leg, or the 4 h hold lies inside the data."""
    if "skip" in t:
        return True
    if all(how != "ZEIT" for how, _px in t["legs"]):
        return True
    return data_end_ms >= t["entry_ms"] + s47.HOLD_MINUTES * M1_MS


def _costed(t: dict[str, Any]) -> dict[str, Any]:
    if "skip" in t:
        return t
    cost_r = t["cost_frac"] / t["risk_frac"]
    return {**t, "cost_r": cost_r, "net_r": t["gross_r"] - cost_r}


def step(root: Path | str, now_ms: int, log: Path | str | None = None) -> dict[str, Any]:
    """Settle open trades, then judge every 5m bar closed since the last step. Returns a short status."""
    root = Path(root)
    log = Path(log) if log else root / "journal.jsonl"
    records = read_log(log)
    st_path = root / "runner.json"
    st = json.loads(st_path.read_text()) if st_path.exists() else {}
    rec = json.loads((root / "state.json").read_text()) if (root / "state.json").exists() else {}
    data_end = int(rec.get("last_ms") or 0) // M1_MS * M1_MS   # last fully closed minute ends here
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
    first = max(today - timedelta(days=WARMUP_DAYS + 1), s47.LIVE_FIRST)
    m = s47.Market(root, first, today, pause="zurueck", reader=read_live_day)
    for i in range(max(0, m.minute(data_end)), m.n):
        m.mvalid[i] = 0   # the running minute and later: not closed, never used for a fill or an exit
    open_ = [r for r in records if r["kind"] == "signal" and not any(
        x["kind"] == "ergebnis" and x["signal_hash"] == r["hash"] for x in records)]
    settled = 0
    for r in open_:
        v = VARIANTS.get(r["variant"])
        if v is None:
            continue   # retired variant (V1_LIMIT of 1.0): left open, not in the report
        sig = _variant_sig(m, r["sig"], v)
        if data_end < sig["end"] + v.get("wait", 1) * M1_MS:
            continue   # the entry minute (or the limit's waiting time) is not closed yet
        t = s47.simulate(m, sig, v["model"], v["min_stop"], v.get("wait", 1))
        if _final(t, data_end):
            append_log(log, {"kind": "ergebnis", "version": VERSION, "setup": r["setup"], "variant": r["variant"],
                             "signal_hash": r["hash"], "trade": _costed(t), "at_ms": now_ms}, records)
            settled += 1
    stopped = stop_rejected(log, records, now_ms)
    busy_until: dict[tuple[str, str], int] = {}
    for r in records:
        key = (r["setup"], r["variant"])
        if r["kind"] == "signal":
            busy_until[key] = max(busy_until.get(key, 0), s47.FOREVER)
        elif r["kind"] == "ergebnis":
            t = r["trade"]
            busy_until[key] = t.get("exit_ms", 0) if "skip" not in t else 0
    lag = now_ms - data_end
    last_done = int(st.get("last_done_end") or 0)
    if not last_done:
        last_done = data_end   # first start: no signals from the warm-up days
    signals = 0
    seen: set[tuple[str, int]] = {(r["setup"], r["sig"]["end"]) for r in records if r["kind"] == "signal"}
    if lag > MAX_LAG_MS:
        last_done = data_end   # kill switch: what happened during the pause is never judged afterwards
    else:
        # C needs the 30m stack bar that closes up to 1 h after the divergence bar: look back that far again
        look_back = s47.C_WAIT_MS + M30_MS
        for k, b in enumerate(m.bars):
            if b["end"] <= last_done - look_back or b["end"] > data_end:
                continue
            for setup in SETUPS:
                if setup in stopped:
                    continue
                if setup != "C" and b["end"] <= last_done:
                    continue
                sig = s47.detect(m, setup, k)
                if sig is None or sig["end"] > data_end or sig["end"] <= last_done or (setup, sig["end"]) in seen:
                    continue
                seen.add((setup, sig["end"]))
                for variant in VARIANTS:
                    if busy_until.get((setup, variant), 0) > sig["end"]:
                        continue
                    append_log(log, {"kind": "signal", "version": VERSION, "setup": setup, "variant": variant,
                                     "sig": sig, "bar_end_ms": b["end"], "at_ms": now_ms}, records)
                    busy_until[(setup, variant)] = s47.FOREVER
                    signals += 1
        last_done = max(last_done, data_end // s47.M5_MS * s47.M5_MS)
    st.update(last_done_end=last_done, last_step_ms=now_ms, lag_ms=lag, paused=lag > MAX_LAG_MS)
    st_path.write_text(json.dumps(st))
    return {"settled": settled, "signals": signals, "lag_s": lag // 1000, "paused": lag > MAX_LAG_MS, "stopped": sorted(stopped)}


def report(log: Path | str) -> dict[str, Any]:
    """Per setup and variant: trades, net R, abort check. Only HAUPT counts for the verdict."""
    records = read_log(Path(log))
    out: dict[str, Any] = {"version": VERSION, "grenzen": "Papier, ohne Funding; Urteil nur fuer HAUPT nach 150 Trades"}
    stopped = {r["setup"] for r in records if r["kind"] == "abbruch"}
    if stopped >= set(s47.SETUPS):
        stopped.add("BASE")
    for setup in SETUPS:
        for variant in VARIANTS:
            res = [r["trade"] for r in records if r["kind"] == "ergebnis" and r["setup"] == setup and r["variant"] == variant]
            trades = [t for t in res if "skip" not in t]
            net = [t["net_r"] for t in trades]
            row: dict[str, Any] = {"signale": len(res), "trades": len(trades), "gestoppt": setup in stopped,
                                   "auslassungen": {k: sum(t.get("skip") == k for t in res) for k in {t.get("skip") for t in res} if k}}
            if net:
                mean = statistics.fmean(net)
                sd = statistics.stdev(net) if len(net) > 1 else 0.0
                upper = mean + 1.96 * sd / math.sqrt(len(net))
                row.update(netto_mittel_r=mean, netto_summe_r=sum(net), gewinner=sum(x > 0 for x in net),
                           obere_grenze_95=upper, verworfen=rejected(net),
                           urteil_faellig=variant == "HAUPT" and len(net) >= TARGET_N)
            out[f"{setup}/{variant}"] = row
    return out


def run(root: Path | str, fetch: Fetch, stop_file: Path | str) -> None:  # pragma: no cover - long-running loop
    from src.dashboard.perp_flow import RateLimited
    rec = LiveFootprint(root, fetch)
    last_save = last_step = 0.0
    while not Path(stop_file).exists():
        try:
            n = rec.step()
            now = time.time()
            if now - last_save >= 30 or n < 1000:
                rec.save()
                last_save = now
            if n < 1000 and now - last_step >= 300:
                print(json.dumps({"t": datetime.now(timezone.utc).isoformat(), **step(root, int(now * 1000))}), flush=True)
                last_step = now
            time.sleep(1.0 if n >= 1000 else 5)   # <= 60 calls/min (weight 20 each), shares the IP with PerpFlow
        except RateLimited as exc:
            print(datetime.now(timezone.utc).isoformat(), "RateLimited", exc, flush=True)
            time.sleep(180)
        except Exception as exc:  # noqa: BLE001 - keep running; the log shows it, the lag guard stops new signals
            print(datetime.now(timezone.utc).isoformat(), type(exc).__name__, str(exc)[:300], flush=True)
            time.sleep(30)
    rec.save()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("run", "report"))
    ap.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    if a.phase == "report":
        print(json.dumps(report(Path(a.dir) / "journal.jsonl"), indent=1, ensure_ascii=False))
        return 0
    from src.dashboard.perp_flow import fetch_json
    run(a.dir, fetch_json, Path(a.dir) / "STOP")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
