"""
A plan's usage in words and bars, for a chat on a phone (research/0025/D5).

Plain text with short lines, so it reads the same wherever it is sent.
"""

from datetime import datetime, timedelta, tzinfo

from plan_usage.headroom import week_elapsed
from plan_usage.usage import Usage, Window

# With a few short words after it, this fits on one line of a phone, even where the blocks are
# drawn as wide as an emoji.
BAR_CELLS = 10


def usage_text(plan: str, usage: Usage, now: datetime, timezone: tzinfo) -> str:
    """
    Both limits, much like Claude Code's /usage, and how the week's use compares with the time
    gone. "Expected" is an even spend over the week: under 100% means there is some to spare.
    """
    weekly, five_hour = usage.weekly, usage.five_hour
    elapsed = week_elapsed(weekly, now)
    # In the first hour or so, one percentage point would read as several times what is expected.
    pace = f"{weekly.used / elapsed:.0%} of expected use" if elapsed >= 0.01 else "week just reset"
    return "\n".join(
        [
            f"{plan}: {pace}",
            f"Week, {_resets(weekly, timezone, '%a %-d %b %H:%M')}",
            f"{_bar(weekly.used)} {weekly.used:.0%} used",
            f"{_bar(elapsed)} {elapsed:.0%} of time",
            f"5 hours, {_resets(five_hour, timezone, '%H:%M')}{_time_left(five_hour, now)}",
            f"{_bar(five_hour.used)} {five_hour.used:.0%} used",
        ]
    )


def _resets(window: Window, timezone: tzinfo, form: str) -> str:
    if window.resets_at is None:
        return "not started"
    return f"resets {window.resets_at.astimezone(timezone):{form}}"


def _time_left(window: Window, now: datetime) -> str:
    if window.resets_at is None:
        return ""
    # Never below zero: a window can end between the reading and now.
    left = max(window.resets_at - now, timedelta(0))
    hours, minutes = divmod(int(left.total_seconds() / 60), 60)
    return f", in {hours}h {minutes}m"


def _bar(fraction: float) -> str:
    """Usage can pass 100%. The bar cannot."""
    filled = min(round(fraction * BAR_CELLS), BAR_CELLS)
    return "▓" * filled + "░" * (BAR_CELLS - filled)
