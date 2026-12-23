"""Level register: one definition per gamma level (Gamma V2, G-3).

Every level the snapshot, the chart and the log use has one ID, one definition and one unit here. The short chart
keys (``call_wall`` ...) stay as they are, because the level log, the zone watch and study S41 read them.
"""
from __future__ import annotations

from typing import Any

OBSERVED = "observed"      # from the exchange's data alone
COMPUTED = "computed"      # mathematics on observed data, no positioning assumption
ESTIMATED = "estimated"    # depends on the dealer positioning assumption

ASSUMPTION = "Modellannahme, nicht beobachtet: Händler long Calls, short Puts"
LOG_SCHEMA = "tim_gamma_levels/2"

REGISTER: dict[str, dict[str, str]] = {
    "gamma_flip": {"kind": ESTIMATED, "unit": "USD (Indexpreis)",
                   "definition": "Vorzeichenwechsel des Modell-GEX, der dem Indexpreis am nächsten liegt (Suche ±15 %)"},
    "call_gamma_wall": {"kind": COMPUTED, "unit": "USD (Strike)",
                        "definition": "Strike mit dem größten Call-Gamma-Exposure am oder über dem Indexpreis, alle Verfälle, Strikes ±35 %"},
    "put_gamma_wall": {"kind": COMPUTED, "unit": "USD (Strike)",
                       "definition": "Strike mit dem größten Put-Gamma-Exposure am oder unter dem Indexpreis, alle Verfälle, Strikes ±35 %"},
    "call_oi_wall": {"kind": OBSERVED, "unit": "USD (Strike)",
                     "definition": "Strike mit dem größten Call-Open-Interest am oder über dem Indexpreis, alle Verfälle, Strikes ±35 %"},
    "put_oi_wall": {"kind": OBSERVED, "unit": "USD (Strike)",
                    "definition": "Strike mit dem größten Put-Open-Interest am oder unter dem Indexpreis, alle Verfälle, Strikes ±35 %"},
    "max_pain": {"kind": COMPUTED, "unit": "USD (Strike)",
                 "definition": "Strike mit der kleinsten Auszahlung an Optionshalter, nur Hauptverfall, Strikes ±35 %; kein Kursziel"},
    "expected_move_high": {"kind": COMPUTED, "unit": "USD", "definition": "Indexpreis + 1 Sigma (ATM-IV) bis Hauptverfall"},
    "expected_move_low": {"kind": COMPUTED, "unit": "USD", "definition": "Indexpreis − 1 Sigma (ATM-IV) bis Hauptverfall"},
}

# chart key -> register ID
LEVEL_IDS = {"flip": "gamma_flip", "call_wall": "call_gamma_wall", "put_wall": "put_gamma_wall",
             "oi_call": "call_oi_wall", "oi_put": "put_oi_wall", "max_pain": "max_pain",
             "em_high": "expected_move_high", "em_low": "expected_move_low"}


def describe(key: str, computed_at: str, expiry_scope: str, source: str, strike_window: float) -> dict[str, Any]:
    """Register fields of one level of a snapshot."""
    level_id = LEVEL_IDS[key]
    entry = REGISTER[level_id]
    return {"level_id": level_id, "definition": entry["definition"].replace("±35 %", f"±{strike_window * 100:.0f} %"), "strike_window": strike_window, "kind": entry["kind"], "unit": entry["unit"],
            "source": source, "computed_at": computed_at, "expiry_scope": expiry_scope,
            "assumption": ASSUMPTION if entry["kind"] == ESTIMATED else None}
