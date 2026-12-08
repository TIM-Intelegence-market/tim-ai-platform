from datetime import datetime, timedelta, timezone

import pytest

from src.paper import PaperDirection
from src.paper.automation import PaperAutomation, PaperPolicy
from src.research.case_engine import ResearchCase

LONG, SHORT = PaperDirection.LONG, PaperDirection.SHORT


def closed_case(at: datetime) -> ResearchCase:
    return ResearchCase("case_test", "BTCUSDT", "1m", at, at, status="CLOSED", outcome="documented")


def enabled() -> PaperAutomation:
    return PaperAutomation(PaperPolicy("test", enabled=True, test_only=True, evaluation_delay=timedelta(minutes=1),
                                       fee_bps=6, slippage_bps=2))


AT = datetime(2026, 10, 1, 10, tzinfo=timezone.utc)
EVALUATED = AT + timedelta(minutes=2)


def test_paper_is_disabled_by_default() -> None:
    engine = PaperAutomation(PaperPolicy("test"))
    with pytest.raises(PermissionError):
        engine.evaluate_case(closed_case(datetime.now(timezone.utc)), datetime.now(timezone.utc) + timedelta(hours=1), 100, 101,
                             direction=LONG)


def test_test_only_journal_costs_and_deduplication() -> None:
    engine = enabled()
    first = engine.evaluate_case(closed_case(AT), EVALUATED, 100, 101, direction=LONG)
    second = engine.evaluate_case(closed_case(AT), EVALUATED, 100, 101, direction=LONG)
    assert first is second and len(engine.entries) == 1  # P-DIR-08
    assert first.fee_fraction == 0.0012
    assert first.slippage_fraction == 0.0004
    assert first.provenance == "TEST_ONLY_PAPER_RESEARCH"


def test_non_test_policy_is_impossible() -> None:
    with pytest.raises(ValueError, match="TEST_ONLY"):
        PaperPolicy("unsafe", test_only=False)


@pytest.mark.parametrize(("start", "end", "side", "gross", "net"), [
    (100, 110, LONG, 0.1, 0.0984),     # P-DIR-01
    (100, 90, LONG, -0.1, -0.1016),    # P-DIR-02
    (100, 90, SHORT, 0.1, 0.0984),     # P-DIR-03, P-DIR-11: costs are subtracted for a short too
    (100, 110, SHORT, -0.1, -0.1016),  # P-DIR-04
])
def test_direction_decides_the_sign_and_costs_always_reduce(start, end, side, gross, net) -> None:
    entry = enabled().evaluate_case(closed_case(AT), EVALUATED, start, end, direction=side)
    assert entry.gross_change_fraction == pytest.approx(gross)
    assert entry.net_change_fraction == pytest.approx(net)
    assert entry.direction is side and isinstance(entry.direction, PaperDirection)  # P-DIR-12


def test_short_mirrors_gross_but_not_net() -> None:  # P-DIR-05
    engine = enabled()
    long = engine.evaluate_case(closed_case(AT), EVALUATED, 100, 110, direction=LONG)
    short = engine.evaluate_case(closed_case(AT), EVALUATED, 100, 110, direction=SHORT)
    assert short.gross_change_fraction == pytest.approx(-long.gross_change_fraction)
    assert short.net_change_fraction == pytest.approx(-0.1016) != pytest.approx(-long.net_change_fraction)
    assert long.journal_id != short.journal_id and len(engine.entries) == 2  # P-DIR-09


@pytest.mark.parametrize("bad", [None, "long", "SIDE", "", 1])
def test_missing_or_invalid_direction_is_refused_without_an_entry(bad) -> None:  # P-DIR-06, P-DIR-07
    engine = enabled()
    with pytest.raises(ValueError, match="direction"):
        engine.evaluate_case(closed_case(AT), EVALUATED, 100, 110, direction=bad)
    with pytest.raises(ValueError, match="direction"):
        engine.evaluate_case(closed_case(AT), EVALUATED, 100, 110)
    assert engine.entries == {}


def test_string_values_of_the_enum_are_accepted() -> None:
    entry = enabled().evaluate_case(closed_case(AT), EVALUATED, 100, 90, direction="SHORT")
    assert entry.direction is SHORT and entry.gross_change_fraction == pytest.approx(0.1)


def test_existing_guards_come_first_and_write_nothing() -> None:  # P-DIR-10
    engine = enabled()
    open_case = ResearchCase("case_open", "BTCUSDT", "1m", AT, AT)
    for call in (lambda: engine.evaluate_case(open_case, EVALUATED, 100, 110, direction=LONG),
                 lambda: engine.evaluate_case(closed_case(AT), AT, 100, 110, direction=LONG),
                 lambda: engine.evaluate_case(closed_case(AT), EVALUATED, 0, 110, direction=LONG)):
        with pytest.raises(ValueError):
            call()
    assert engine.entries == {}
