"""Trimmed copies of what both programs really answer. The parsers must give them one shape."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from plan_usage.display import usage_text
from plan_usage.headroom import most_headroom, weekly_headroom
from plan_usage.refusals import Refusals
from plan_usage.usage import Usage, UsageError, Window, parse_chatgpt, parse_claude

NOW = datetime(2026, 12, 22, 4, 0, tzinfo=UTC)
FIVE_HOUR_RESET = datetime(2026, 12, 22, 9, 20, tzinfo=UTC)
WEEKLY_RESET = datetime(2026, 12, 25, 11, 0, tzinfo=UTC)


def _claude(five_hour: dict | None) -> dict:
    weekly = {"utilization": 41, "resets_at": "2026-12-25T11:00:00+00:00"}
    limits = {"five_hour": five_hour, "seven_day": weekly, "seven_day_opus": None}
    return {"response": {"request_id": "usage", "response": {"rate_limits": limits}}}


def _chatgpt(primary_minutes: int = 300) -> dict:
    primary = {
        "usedPercent": 6,
        "windowDurationMins": primary_minutes,
        "resetsAt": int(FIVE_HOUR_RESET.timestamp()),
    }
    secondary = {
        "usedPercent": 41,
        "windowDurationMins": 10080,
        "resetsAt": int(WEEKLY_RESET.timestamp()),
    }
    limits = {"limitId": "codex", "primary": primary, "secondary": secondary}
    return {"id": "usage", "result": {"rateLimits": limits}}


def test_both_plans_read_to_the_same_shape():
    expected = Usage(Window(0.06, FIVE_HOUR_RESET), Window(0.41, WEEKLY_RESET))
    five_hour = {"utilization": 6, "resets_at": "2026-12-22T09:20:00+00:00"}
    assert parse_claude(_claude(five_hour)) == expected
    assert parse_chatgpt(_chatgpt()) == expected


@pytest.mark.parametrize("window", [None, {"utilization": 0, "resets_at": None}])
def test_a_window_nobody_has_started_is_unused(window):
    assert parse_claude(_claude(window)).five_hour == Window(0.0, None)


def test_unknown_shapes_raise():
    with pytest.raises(UsageError):
        parse_claude({"response": {"subtype": "error", "error": "unsupported"}})
    with pytest.raises(UsageError):
        parse_chatgpt({"id": "usage", "error": {"message": "not signed in"}})
    with pytest.raises(UsageError):
        parse_chatgpt(_chatgpt(primary_minutes=10080))


def test_usage_is_shown_against_the_time_gone():
    halfway, soon = NOW + timedelta(days=3.5), NOW + timedelta(hours=2, minutes=5)
    usage = Usage(Window(1.05, soon), Window(0.4, halfway))
    assert usage_text("Claude", usage, NOW, ZoneInfo("Pacific/Auckland")).splitlines() == [
        "Claude: 80% of expected use",
        "Week, resets Sat 26 Dec 05:00",
        "▓▓▓▓░░░░░░ 40% used",
        "▓▓▓▓▓░░░░░ 50% of time",
        "5 hours, resets 19:05, in 2h 5m",
        "▓▓▓▓▓▓▓▓▓▓ 105% used",
    ]


def test_a_plan_nobody_has_started_can_be_shown():
    text = usage_text("Claude", Usage(Window(0.0, None), Window(0.0, None)), NOW, UTC)
    assert "week just reset" in text and "5 hours, not started" in text


def test_what_is_left_counts_for_more_near_the_reset():
    def week(used: float, days_left: float) -> Usage:
        return Usage(Window(0.0, None), Window(used, NOW + timedelta(days=days_left)))

    assert weekly_headroom(week(0.5, 3.5).weekly, NOW) == 0
    usage = {"half left on day two": week(0.5, 5), "half left on the last day": week(0.5, 1)}
    assert most_headroom(usage, NOW) == "half left on the last day"
    assert most_headroom({}, NOW) is None


def test_a_resting_plans_refusal_is_kept_once_a_session():
    refusals = Refusals()
    limit = SimpleNamespace(kind="limit", detail="usage limit", until=100.0)
    for session in ("a", "a", "b"):
        refusals.add(session, "kevin", limit)
    refusals.add("a", "kevin", SimpleNamespace(kind="limit", detail="usage limit", until=200.0))
    assert [(r["session"], r["until"]) for r in refusals.listed()] == [
        ("a", 100.0),
        ("b", 100.0),
        ("a", 200.0),
    ]
