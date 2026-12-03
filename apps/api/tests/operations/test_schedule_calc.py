"""Schedule timing: validation, cron, intervals, timezones and daylight-saving transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.operations.schedule_calc import ScheduleError, Timing, describe, normalize, occurrences

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
NY = ZoneInfo("America/New_York")


def _n(**kw: object) -> Timing:
    return normalize(Timing(**kw), min_interval_seconds=300, now=NOW)  # type: ignore[arg-type]


def test_daily_and_weekly_build_cron_in_local_time() -> None:
    daily = _n(kind="daily", timezone="Europe/London", time_of_day="09:15")
    assert daily.cron_expression == "15 9 * * *"
    weekly = _n(kind="weekly", timezone="UTC", time_of_day="06:00", weekdays=("fri", "mon"))
    assert weekly.cron_expression == "0 6 * * mon,fri"
    runs = occurrences(weekly, after=NOW, count=3)
    assert [r.strftime("%a %H:%M") for r in runs] == ["Mon 06:00", "Fri 06:00", "Mon 06:00"]
    assert "Weekly on Mon, Fri" in describe(weekly)


def test_spring_forward_nonexistent_time_runs_after_the_gap_once() -> None:
    t = _n(kind="daily", timezone="America/New_York", time_of_day="02:30")
    runs = occurrences(t, after=datetime(2026, 3, 7, 12, tzinfo=UTC), count=3)
    local = [r.astimezone(NY) for r in runs]
    assert local[0].strftime("%Y-%m-%d %H:%M %Z") == "2026-03-08 03:30 EDT"  # 02:30 does not exist
    assert local[1].strftime("%H:%M %Z") == "02:30 EDT"
    assert len(set(runs)) == 3


def test_fall_back_ambiguous_time_runs_once_at_first_occurrence() -> None:
    t = _n(kind="daily", timezone="America/New_York", time_of_day="01:30")
    runs = occurrences(t, after=datetime(2026, 10, 31, 12, tzinfo=UTC), count=2)
    first = runs[0].astimezone(NY)
    assert first.strftime("%Y-%m-%d %H:%M %Z") == "2026-11-01 01:30 EDT"  # first of the two
    assert runs[1] - runs[0] == timedelta(hours=25)


def test_dst_collisions_are_deduplicated_and_strictly_increasing() -> None:
    t = _n(kind="cron", timezone="America/New_York", cron_expression="*/30 1-3 * * *")
    runs = occurrences(t, after=datetime(2026, 3, 8, 5, tzinfo=UTC), count=6)
    assert runs == sorted(set(runs))
    assert [r.astimezone(NY).strftime("%H:%M") for r in runs[:4]] == [
        "01:00",
        "01:30",
        "03:00",
        "03:30",
    ]


def test_interval_is_utc_arithmetic_from_the_anchor() -> None:
    t = _n(kind="interval", interval_seconds=3600, start_at=datetime(2026, 3, 1, 10, 5, tzinfo=UTC))
    assert occurrences(t, after=NOW, count=2) == [
        datetime(2026, 3, 1, 12, 5, tzinfo=UTC),
        datetime(2026, 3, 1, 13, 5, tzinfo=UTC),
    ]


def test_once_and_end_bound() -> None:
    once = _n(kind="once", start_at=NOW + timedelta(hours=1))
    assert occurrences(once, after=NOW, count=5) == [NOW + timedelta(hours=1)]
    assert occurrences(once, after=NOW + timedelta(hours=2), count=5) == []
    bounded = _n(kind="interval", interval_seconds=600, end_at=NOW + timedelta(minutes=35))
    assert len(occurrences(bounded, after=NOW, count=10)) == 3


@pytest.mark.parametrize(
    ("timing", "message"),
    [
        (Timing(kind="cron", cron_expression="* * * * *"), "minimum interval"),
        (Timing(kind="cron", cron_expression="0 0 * * * *"), "5-field"),
        (Timing(kind="cron", cron_expression="@reboot"), "5-field"),
        (Timing(kind="cron", cron_expression="61 * * * *"), "not valid"),
        (Timing(kind="cron", cron_expression="0 9 * * *; rm -rf /"), "5-field"),
        (Timing(kind="interval", interval_seconds=60), "at least 5 minutes"),
        (Timing(kind="once", start_at=NOW - timedelta(minutes=1)), "future"),
        (Timing(kind="daily", time_of_day="25:00"), "HH:MM"),
        (Timing(kind="weekly", time_of_day="09:00"), "weekday"),
        (Timing(kind="daily", time_of_day="09:00", timezone="Mars/Olympus"), "Unknown timezone"),
        (
            Timing(kind="daily", time_of_day="09:00", timezone="../../etc/passwd"),
            "Unknown timezone",
        ),
        (Timing(kind="hourly"), "Unsupported"),
    ],
)
def test_invalid_timings_are_refused(timing: Timing, message: str) -> None:
    with pytest.raises(ScheduleError, match=message):
        normalize(timing, min_interval_seconds=300, now=NOW)


def test_irregular_cron_below_minimum_gap_is_refused() -> None:
    with pytest.raises(ScheduleError, match="minimum interval"):
        _n(kind="cron", cron_expression="0,1 9 * * *")
