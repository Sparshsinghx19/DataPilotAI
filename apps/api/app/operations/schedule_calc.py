"""Schedule timing (pure, deterministic; docs/operations.md §Timing).

Kinds:

* ``once`` — one instant (``start_at``, UTC).
* ``interval`` — ``start_at + k * interval_seconds`` (UTC arithmetic; daylight-saving changes do
  not shift it).
* ``daily`` / ``weekly`` — a local wall-clock time (and weekdays) in an IANA timezone; stored as
  the equivalent 5-field cron expression.
* ``cron`` — a standard 5-field expression (minute hour day-of-month month day-of-week; lists,
  ranges, steps and month/day names). Seconds fields, ``@reboot`` and other macros are refused.
  As in Vixie cron, when both day fields are restricted a day matches if *either* matches.

Wall-clock kinds are evaluated in local time, then converted to UTC:

* a local time that does not exist (spring forward) runs at the same offset past the transition,
  e.g. 02:30 becomes 03:30 local;
* a local time that occurs twice (fall back) runs once, at its first occurrence;
* two candidate times that map to the same instant run once.

Occurrences closer together than ``min_interval_seconds`` are refused when the schedule is saved.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from croniter import croniter  # type: ignore[import-untyped]

KINDS = ("once", "interval", "daily", "weekly", "cron")
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CRON_FIELD = re.compile(r"^[A-Za-z0-9*/,\-]{1,64}$")
_SCAN_LIMIT = 2000
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ScheduleError(ValueError):
    """A schedule configuration that cannot be accepted (message is safe to show)."""


@dataclass(frozen=True)
class Timing:
    kind: str
    timezone: str = "UTC"
    cron_expression: str | None = None
    interval_seconds: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    time_of_day: str | None = None
    weekdays: tuple[str, ...] = field(default_factory=tuple)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def zone(name: str) -> ZoneInfo:
    if not name or len(name) > 64 or name not in _zones():
        raise ScheduleError(f"Unknown timezone {name!r}; use an IANA name such as Europe/London.")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScheduleError(f"Unknown timezone {name!r}.") from None


_ZONES: set[str] = set()


def _zones() -> set[str]:
    if not _ZONES:
        _ZONES.update(available_timezones())
        _ZONES.add("UTC")
    return _ZONES


def cron_for(kind: str, time_of_day: str | None, weekdays: tuple[str, ...]) -> str:
    """The cron expression of a daily or weekly wall-clock schedule."""
    match = _TIME.match(time_of_day or "")
    if not match:
        raise ScheduleError("Choose a time of day as HH:MM (24-hour clock).")
    hour, minute = int(match.group(1)), int(match.group(2))
    if kind == "daily":
        return f"{minute} {hour} * * *"
    days = [d.lower()[:3] for d in weekdays]
    if not days or any(d not in WEEKDAYS for d in days):
        raise ScheduleError("Choose at least one weekday (mon-sun).")
    ordered = [d for d in WEEKDAYS if d in set(days)]
    return f"{minute} {hour} * * {','.join(ordered)}"


def normalize(timing: Timing, *, min_interval_seconds: int, now: datetime) -> Timing:
    """Validate a timing and return it in canonical form (cron derived for daily/weekly)."""
    if timing.kind not in KINDS:
        raise ScheduleError(f"Unsupported schedule type {timing.kind!r}.")
    zone(timing.timezone)
    start = utc(timing.start_at) if timing.start_at else None
    end = utc(timing.end_at) if timing.end_at else None
    if end is not None and end <= now:
        raise ScheduleError("The end time must be in the future.")
    if start is not None and end is not None and end <= start:
        raise ScheduleError("The end time must be after the start time.")
    cron = None
    interval = None
    if timing.kind == "once":
        if start is None:
            raise ScheduleError("Choose when the one-time run happens.")
        if start <= now:
            raise ScheduleError("A one-time run must be scheduled in the future.")
        end = None
    elif timing.kind == "interval":
        interval = int(timing.interval_seconds or 0)
        if interval < min_interval_seconds:
            raise ScheduleError(
                f"The interval must be at least {min_interval_seconds // 60} minutes."
            )
        if interval > 366 * 86_400:
            raise ScheduleError("The interval must be at most one year.")
        start = start or now
    else:
        if timing.kind in {"daily", "weekly"}:
            cron = cron_for(timing.kind, timing.time_of_day, timing.weekdays)
        else:
            cron = _check_cron(timing.cron_expression or "")
    canonical = Timing(
        kind=timing.kind,
        timezone=timing.timezone,
        cron_expression=cron,
        interval_seconds=interval,
        start_at=start,
        end_at=end,
        time_of_day=timing.time_of_day if timing.kind in {"daily", "weekly"} else None,
        weekdays=tuple(d for d in WEEKDAYS if d in {w.lower()[:3] for w in timing.weekdays})
        if timing.kind == "weekly"
        else (),
    )
    if cron is not None:
        upcoming = occurrences(canonical, after=now, count=200)
        if not upcoming:
            raise ScheduleError("This cron expression never matches a future time.")
        gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(upcoming)]
        if gaps and min(gaps) < min_interval_seconds:
            raise ScheduleError(
                "Runs would be closer together than the minimum interval of "
                f"{min_interval_seconds // 60} minutes."
            )
    return canonical


def _check_cron(expression: str) -> str:
    fields = expression.split()
    if len(fields) != 5 or not all(_CRON_FIELD.match(f) for f in fields):
        raise ScheduleError(
            "Use a standard 5-field cron expression: minute hour day-of-month month "
            "day-of-week (no seconds field or @ macros)."
        )
    normalized = " ".join(fields)
    if not croniter.is_valid(normalized):
        raise ScheduleError("The cron expression is not valid.")
    return normalized


def occurrences(
    timing: Timing, *, after: datetime, count: int, until: datetime | None = None
) -> list[datetime]:
    """Up to ``count`` occurrence instants (UTC) strictly after ``after`` and not after
    ``until`` / ``end_at``."""
    after = utc(after)
    bounds = [utc(x) for x in (until, timing.end_at) if x is not None]
    limit = min(bounds) if bounds else None
    out: list[datetime] = []

    def accept(instant: datetime) -> bool:
        if limit is not None and instant > limit:
            return False
        if instant > after and (not out or instant > out[-1]):
            out.append(instant)
        return True

    if timing.kind == "once":
        if timing.start_at is not None:
            accept(utc(timing.start_at))
        return out[:count]
    if timing.kind == "interval":
        step = timedelta(seconds=int(timing.interval_seconds or 0))
        anchor = utc(timing.start_at or after)
        if step.total_seconds() <= 0:
            return out
        k = 0 if after < anchor else int((after - anchor) / step) + 1
        while len(out) < count:
            if not accept(anchor + k * step):
                break
            k += 1
        return out
    tz = zone(timing.timezone)
    start_local = after.astimezone(tz).replace(tzinfo=None)
    iterator = croniter(timing.cron_expression or "", start_local)
    for _ in range(_SCAN_LIMIT):
        if len(out) >= count:
            break
        naive: datetime = iterator.get_next(datetime)
        if not accept(local_to_utc(naive, tz)):
            break
    return out


def local_to_utc(naive: datetime, tz: ZoneInfo) -> datetime:
    """Wall-clock time to UTC: first occurrence of ambiguous times; nonexistent times move
    forward by the size of the gap."""
    return naive.replace(tzinfo=tz, fold=0).astimezone(UTC)


def describe(timing: Timing) -> str:
    """A short human description (UI and alert messages)."""
    if timing.kind == "once":
        return "Once"
    if timing.kind == "interval":
        seconds = int(timing.interval_seconds or 0)
        if seconds % 86_400 == 0:
            return f"Every {seconds // 86_400} day(s)"
        if seconds % 3600 == 0:
            return f"Every {seconds // 3600} hour(s)"
        return f"Every {seconds // 60} minute(s)"
    if timing.kind == "daily":
        return f"Daily at {timing.time_of_day} ({timing.timezone})"
    if timing.kind == "weekly":
        days = ", ".join(d.capitalize() for d in timing.weekdays)
        return f"Weekly on {days} at {timing.time_of_day} ({timing.timezone})"
    return f"Cron {timing.cron_expression} ({timing.timezone})"
