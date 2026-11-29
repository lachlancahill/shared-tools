"""
Folding the usage log into the chart's buckets (chat_kit/data/usage.py).

The query is mocked; what is pinned is the bucketing - by day or by week, with
every period in the range present so the axis is continuous - and that the
sums are per (period, user, model).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from chat_kit.data import usage


def _log(timestamp: str, user_id: str, model_id: str, cost: float, tokens=(10, 5)) -> dict:
    return {
        "timestamp": datetime.fromisoformat(timestamp).replace(tzinfo=UTC),
        "user_id": user_id,
        "model_id": model_id,
        "cost": cost,
        "prompt_tokens": tokens[0],
        "completion_tokens": tokens[1],
    }


@pytest.fixture
def log(monkeypatch):
    """A fake usage_log collection; `since` is what the query was given."""
    rows: list[dict] = []
    seen: dict = {}

    class Query:
        def where(self, *, filter):
            seen["since"] = filter.value
            return self

        def stream(self):
            return [
                SimpleNamespace(to_dict=lambda r=r: r)
                for r in rows
                if r["timestamp"] >= seen["since"]
            ]

    monkeypatch.setattr(usage, "get_db", lambda: SimpleNamespace(collection=lambda name: Query()))
    return rows, seen


def _today(monkeypatch, iso: str) -> None:
    fixed = datetime.fromisoformat(iso).replace(tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    monkeypatch.setattr(usage, "datetime", Clock)


def test_days_are_summed_per_user_and_model_and_every_day_is_present(log, monkeypatch):
    rows, seen = log
    _today(monkeypatch, "2026-09-21T10:00:00")
    rows += [
        _log("2026-09-20T09:00:00", "u1", "m1", 0.25),
        _log("2026-09-20T18:00:00", "u1", "m1", 0.75),
        _log("2026-09-20T18:30:00", "u1", "m2", 0.10),
        _log("2026-09-21T01:00:00", "u2", "m1", 0.05),
        _log("2026-09-01T01:00:00", "u2", "m1", 9.99),  # outside the range
    ]

    result = usage.usage_by_period(7)

    assert result["granularity"] == "day"
    assert result["periods"] == [f"2026-09-{d}" for d in ("15", "16", "17", "18", "19", "20", "21")]
    assert seen["since"] == datetime(2026, 9, 15, tzinfo=UTC)
    assert result["rows"] == [
        {
            "period": "2026-09-20",
            "user_id": "u1",
            "model_id": "m1",
            "cost": 1.0,
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "requests": 2,
        },
        {
            "period": "2026-09-20",
            "user_id": "u1",
            "model_id": "m2",
            "cost": 0.10,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "requests": 1,
        },
        {
            "period": "2026-09-21",
            "user_id": "u2",
            "model_id": "m1",
            "cost": 0.05,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "requests": 1,
        },
    ]


def test_a_long_range_is_folded_into_monday_weeks(log, monkeypatch):
    rows, seen = log
    _today(monkeypatch, "2026-09-21T10:00:00")  # a Monday
    rows += [
        _log("2026-09-16T09:00:00", "u1", "m1", 1.0),  # Wednesday -> w/c 14 Sep
        _log("2026-09-20T09:00:00", "u1", "m1", 1.0),  # Sunday -> same week
        _log("2026-09-21T09:00:00", "u1", "m1", 1.0),  # Monday -> w/c 21 Sep
    ]

    result = usage.usage_by_period(365)

    assert result["granularity"] == "week"
    assert result["periods"][-2:] == ["2026-09-14", "2026-09-21"]
    assert all(datetime.fromisoformat(p).weekday() == 0 for p in result["periods"])
    # The range starts on the Monday of the week 365 days ago, so the first
    # week is not cut short.
    assert seen["since"].weekday() == 0
    assert [(r["period"], r["cost"]) for r in result["rows"]] == [
        ("2026-09-14", 2.0),
        ("2026-09-21", 1.0),
    ]


def test_an_empty_range_still_has_its_periods(log, monkeypatch):
    _today(monkeypatch, "2026-09-21T10:00:00")
    result = usage.usage_by_period(30)
    assert len(result["periods"]) == 30
    assert result["rows"] == []
