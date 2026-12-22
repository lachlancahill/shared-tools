"""
What a plan proxy remembers of the plan's refusals, for whoever tells a person (research/0025).

In memory only: a restart forgets them, which is right, because a restart is often the fix.
"""

import threading
import time
import uuid
from collections import deque
from typing import Protocol

KEPT = 100


class Refusal(Protocol):
    """Both plan packages' `Refusal`."""

    @property
    def kind(self) -> str: ...
    @property
    def detail(self) -> str: ...
    @property
    def until(self) -> float: ...


class Refusals:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: deque[dict] = deque(maxlen=KEPT)

    def add(self, session: str, caller: str, refusal: Refusal) -> None:
        """Keep it once a session: while a plan rests, every call meets the same refusal."""
        same = {"session": session, "caller": caller, "detail": refusal.detail}
        with self._lock:
            for kept in self._kept:
                if same.items() <= kept.items() and kept["until"] == refusal.until:
                    return
            self._kept.append(
                {
                    "id": uuid.uuid4().hex,
                    "at": time.time(),
                    "kind": refusal.kind,
                    "until": refusal.until,
                    **same,
                }
            )

    def listed(self) -> list[dict]:
        """Oldest first."""
        with self._lock:
            return [dict(kept) for kept in self._kept]

    def outline(self) -> list[dict]:
        """`listed` without whose call it was or what was said, for a caller who may not know."""
        return [{key: kept[key] for key in ("id", "at", "kind", "until")} for kept in self.listed()]
