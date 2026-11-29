"""
Spend over time, from the per-request usage log.

`users.record_usage` writes one `usage_log` row per billed call - who, which
model, which conversation, tokens, cost, when. That is the only record that can
answer "who spent what, on which model, last week"; the totals on the user
document are lifetime and say nothing about time. This module folds those rows
into one bucket per (period, user, model), which is small enough to send to the
browser whole and let it filter and stack without another round trip.

The log is read with one range query on `timestamp`, which needs no composite
index (a single-field range is served by the automatic index). The collection
is hundreds of rows a quarter, so reading a range whole is cheaper than any
scheme for keeping running aggregates in step with it.
"""

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from chat_kit.data.firestore import get_db
from chat_kit.data.users import USAGE_LOG
from chat_kit.lazy import firestore

logger = logging.getLogger(__name__)

# Past this many days a daily bar is too thin to read, so the log is folded
# into weeks (Monday-start) instead.
WEEKLY_ABOVE_DAYS = 120


def _period(day: date, weekly: bool) -> date:
    """The bucket a day falls in: the day itself, or the Monday of its week."""
    if weekly:
        return day - timedelta(days=day.weekday())
    return day


def usage_by_period(days: int) -> dict[str, Any]:
    """
    Spend for the last `days` days, bucketed by period, user and model.

    Returns the bucket boundaries (every period in the range, empty ones
    included, so the chart's axis is continuous), the aggregated rows, and
    whether the periods are days or weeks.
    """
    today = datetime.now(UTC).date()
    weekly = days > WEEKLY_ABOVE_DAYS
    start = _period(today - timedelta(days=days - 1), weekly)
    since = datetime(start.year, start.month, start.day, tzinfo=UTC)

    totals: dict[tuple[date, str, str], dict[str, float]] = defaultdict(
        lambda: {"cost": 0.0, "prompt_tokens": 0, "completion_tokens": 0, "requests": 0}
    )
    docs = (
        get_db()
        .collection(USAGE_LOG)
        .where(filter=firestore.FieldFilter("timestamp", ">=", since))
        .stream()
    )
    for doc in docs:
        row = doc.to_dict() or {}
        key = (
            _period(row["timestamp"].date(), weekly),
            row.get("user_id", ""),
            row.get("model_id", ""),
        )
        bucket = totals[key]
        bucket["cost"] += float(row.get("cost", 0.0))
        bucket["prompt_tokens"] += int(row.get("prompt_tokens", 0))
        bucket["completion_tokens"] += int(row.get("completion_tokens", 0))
        bucket["requests"] += 1

    step = timedelta(days=7 if weekly else 1)
    periods: list[date] = []
    period = start
    while period <= today:
        periods.append(period)
        period += step

    rows = [
        {"period": period.isoformat(), "user_id": user_id, "model_id": model_id, **bucket}
        for (period, user_id, model_id), bucket in sorted(totals.items())
    ]
    logger.info(
        "Aggregated %d usage rows into %d buckets over %d days",
        sum(int(r["requests"]) for r in rows),
        len(rows),
        days,
    )
    return {
        "granularity": "week" if weekly else "day",
        "periods": [p.isoformat() for p in periods],
        "rows": rows,
    }
