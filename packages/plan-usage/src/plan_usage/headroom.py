"""
Which plan has more to spare (research/0025).

Pure functions: no I/O, and `now` is passed in. When a plan is too close to its limits to use
is the app's own decision, so no thresholds live here.
"""

from datetime import datetime, timedelta

from plan_usage.usage import Usage, Window

WEEK = timedelta(days=7)


def weekly_headroom(weekly: Window, now: datetime) -> float:
    """
    How far usage is behind an even spend over the week, as a fraction of the allowance.

    Unused allowance counts for more as the reset nears, because it is about to be lost. A
    week nobody has started has none to lose yet. Rounded, so that float error cannot fail a
    reading that is exactly on a threshold.
    """
    return round(week_elapsed(weekly, now) - weekly.used, 6)


def week_elapsed(weekly: Window, now: datetime) -> float:
    """How much of the plan's week is gone, as a fraction. None of a week nobody has started."""
    return 0.0 if weekly.resets_at is None else 1 - (weekly.resets_at - now) / WEEK


def most_headroom(usage: dict[str, Usage], now: datetime) -> str | None:
    """The plan with the most weekly headroom, or None if there are none to choose from."""
    return max(usage, key=lambda plan: weekly_headroom(usage[plan].weekly, now), default=None)
