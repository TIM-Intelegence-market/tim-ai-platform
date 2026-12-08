"""Test for N5: P21-4-03 walk_forward Monatsende - Tag klemmen."""
import pytest

from src.research_lab.stats.inference import walk_forward_windows


def _ms(dt_str: str) -> int:
    """Parse ISO datetime string to milliseconds since epoch (UTC)."""
    from datetime import datetime, timezone
    return int(datetime.fromisoformat(dt_str.replace("Z", "+00:00")).timestamp() * 1000)


def test_walk_forward_month_end_clamp_jan31():
    """Jan 31 + 1 month should clamp to Feb 28 (non-leap) or Feb 29 (leap)."""
    # Non-leap year 2023: Jan 31 + 1 month = Feb 28
    start = _ms("2023-01-31T00:00:00Z")
    # Need end_ms >= start + fit_months + test_months = Jan 31 + 2 months = Mar 31 (clamped)
    windows = walk_forward_windows(start, _ms("2023-04-01T00:00:00Z"), fit_months=1, test_months=1)
    assert len(windows) >= 1
    from datetime import datetime, timezone
    fit_end_dt = datetime.fromtimestamp(windows[0].fit_end / 1000, tz=timezone.utc)
    assert fit_end_dt.month == 2
    assert fit_end_dt.day == 28  # clamped from 31 to 28


def test_walk_forward_month_end_clamp_feb29_leap():
    """Feb 29 (leap year) + 1 month should clamp to Mar 29."""
    start = _ms("2024-02-29T00:00:00Z")  # 2024 is leap year
    windows = walk_forward_windows(start, _ms("2024-05-01T00:00:00Z"), fit_months=1, test_months=1)
    assert len(windows) >= 1
    from datetime import datetime, timezone
    fit_end_dt = datetime.fromtimestamp(windows[0].fit_end / 1000, tz=timezone.utc)
    assert fit_end_dt.month == 3
    assert fit_end_dt.day == 29  # Feb 29 -> Mar 29 (March has 31 days, so 29 is valid)


def test_walk_forward_month_end_clamp_mar31():
    """Mar 31 + 1 month should clamp to Apr 30."""
    start = _ms("2023-03-31T00:00:00Z")
    windows = walk_forward_windows(start, _ms("2023-06-01T00:00:00Z"), fit_months=1, test_months=1)
    assert len(windows) >= 1
    from datetime import datetime, timezone
    fit_end_dt = datetime.fromtimestamp(windows[0].fit_end / 1000, tz=timezone.utc)
    assert fit_end_dt.month == 4
    assert fit_end_dt.day == 30  # clamped from 31 to 30


def test_walk_forward_month_end_multiple_steps():
    """Leadership 0r: every boundary is the original start + k months, clamped once, so the day does not drift down
    to 28 for good after one short month (Jan 31 -> Feb 28 -> Mar 31 -> Apr 30 ...)."""
    from datetime import datetime, timezone
    start = _ms("2023-01-31T00:00:00Z")
    windows = walk_forward_windows(start, _ms("2023-08-01T00:00:00Z"), fit_months=1, test_months=1)
    day = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%m-%d")
    assert [(day(w.fit_start), day(w.fit_end), day(w.test_end)) for w in windows] == [
        ("01-31", "02-28", "03-31"), ("02-28", "03-31", "04-30"), ("03-31", "04-30", "05-31"),
        ("04-30", "05-31", "06-30"), ("05-31", "06-30", "07-31")]


def _month_end_starts():
    from datetime import datetime, timezone
    for year in range(2019, 2025):
        for month in range(1, 13):
            for day in (28, 29, 30, 31):
                try:
                    yield int(datetime(year, month, day, tzinfo=timezone.utc).timestamp() * 1000)
                except ValueError:
                    continue


# Review N5-2 / critique N5: clamping is not reversible, so "start + 24 + 6" and "(start + 6) + 24" may differ by a
# day. Windows must tile without gap or overlap: test_end of window k == fit_end of window k+1, for every start day.
@pytest.mark.parametrize(("fit_months", "test_months"), [(24, 6), (24, 1), (1, 1), (12, 3)])
def test_walk_forward_windows_tile_without_gap_or_overlap(fit_months, test_months):
    starts = list(_month_end_starts())
    assert len(starts) == 248
    end = _ms("2030-01-01T00:00:00Z")
    deviations = []
    for start in starts:
        windows = walk_forward_windows(start, end, fit_months=fit_months, test_months=test_months)
        assert windows and windows[0].fit_start == start
        for a, b in zip(windows, windows[1:]):
            if a.test_end != b.fit_end:
                deviations.append((start, a.test_end, b.fit_end))
    assert deviations == []
