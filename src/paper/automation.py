from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from src.research.case_engine import ResearchCase


class PaperDirection(StrEnum):
    """Side of the hypothetical trade. There is no default: a missing side was silently LONG before (P21-4-01)."""

    LONG = "LONG"
    SHORT = "SHORT"


def _direction(value: object) -> PaperDirection:
    if isinstance(value, PaperDirection):
        return value
    if isinstance(value, str) and value in PaperDirection.__members__.values():
        return PaperDirection(value)
    raise ValueError(f"paper direction must be LONG or SHORT, got {value!r}")


@dataclass(frozen=True, slots=True)
class PaperPolicy:
    policy_id: str
    enabled: bool = False
    test_only: bool = True
    evaluation_delay: timedelta = timedelta(minutes=15)
    fee_bps: float = 6.0
    slippage_bps: float = 2.0

    def __post_init__(self) -> None:
        if self.fee_bps <= 0 or self.slippage_bps <= 0:
            raise ValueError("Paper fees and slippage must be positive")
        if not self.test_only:
            raise ValueError("V1 paper automation is TEST_ONLY")


@dataclass(frozen=True, slots=True)
class PaperJournalEntry:
    journal_id: str
    case_id: str
    policy_id: str
    observed_at: datetime
    evaluated_at: datetime
    hypothetical_reference_start: float
    hypothetical_reference_end: float
    gross_change_fraction: float
    fee_fraction: float
    slippage_fraction: float
    net_change_fraction: float
    direction: PaperDirection = PaperDirection.LONG  # always set by evaluate_case; keeps the field order backward compatible
    provenance: str = "TEST_ONLY_PAPER_RESEARCH"
    limitation: str = "Hypothetical evaluation only; not an order, fill, signal, or profitability claim."


class PaperAutomation:
    """Explicit TEST_ONLY case evaluation. It has no exchange or order interface."""

    def __init__(self, policy: PaperPolicy) -> None:
        self.policy = policy
        self.entries: dict[str, PaperJournalEntry] = {}

    def evaluate_case(self, case: ResearchCase, evaluated_at: datetime, start_price: float, end_price: float, *,
                      direction: PaperDirection | str | None = None) -> PaperJournalEntry:
        """Hypothetical result of a closed case. ``direction`` is required; it comes from the trade plan, never the price."""
        if not self.policy.enabled:
            raise PermissionError("Paper policy is disabled")
        if case.status != "CLOSED" or case.outcome is None:
            raise ValueError("Research case must be closed with a documented outcome")
        if evaluated_at < case.updated_at + self.policy.evaluation_delay:
            raise ValueError("Evaluation delay has not elapsed")
        if start_price <= 0 or end_price <= 0:
            raise ValueError("Reference prices must be positive")
        side = _direction(direction)
        identity = f"{case.case_id}|{self.policy.policy_id}|{evaluated_at.isoformat()}|{side.value}"
        journal_id = "paper_" + hashlib.sha256(identity.encode()).hexdigest()[:20]
        if journal_id in self.entries:
            return self.entries[journal_id]
        move = end_price / start_price - 1
        gross = move if side is PaperDirection.LONG else -move
        fees = self.policy.fee_bps * 2 / 10_000
        slippage = self.policy.slippage_bps * 2 / 10_000
        entry = PaperJournalEntry(journal_id, case.case_id, self.policy.policy_id, case.opened_at, evaluated_at, start_price, end_price, gross, fees, slippage, gross - fees - slippage, side)
        self.entries[journal_id] = entry
        return entry
