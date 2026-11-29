"""
Failed-attempt throttling for the two forms that take a guess: login and signup.

Nothing limited either before, so a password - or the invite code - could be
guessed as fast as the network allowed. The count has to live in Firestore
rather than in memory: Cloud Run serves requests from however many instances it
likes, and a per-process counter would give an attacker a fresh budget on each.

Counting is by **fixed window**. A failure increments the document for the
current window (`key` plus the window's number), so recording one is a single
blind write with no read-modify-write to race. The cost of that simplicity is
that an attacker who times it across a window boundary gets up to twice the
limit - irrelevant at these numbers. See research/0045.

Keys are hashed into document ids: a typed username can hold any character,
including the `/` Firestore refuses in an id, and hashing also keeps what a
stranger typed at the login form out of the console in readable form.
"""

import hashlib
import logging
import time

from chat_kit.data.firestore import get_db
from chat_kit.lazy import firestore

logger = logging.getLogger(__name__)

FAILED_ATTEMPTS = "failed_attempts"


def _document(key: str, window_seconds: int):
    window = int(time.time() // window_seconds)
    digest = hashlib.sha256(f"{key}|{window_seconds}|{window}".encode()).hexdigest()
    return get_db().collection(FAILED_ATTEMPTS).document(digest)


def is_locked(key: str, limit: int, window_seconds: int) -> bool:
    """Whether `key` has already failed `limit` times in the current window."""
    snapshot = _document(key, window_seconds).get()
    return snapshot.exists and (snapshot.to_dict() or {}).get("count", 0) >= limit


def record_failure(key: str, window_seconds: int) -> None:
    """Count one failed attempt against `key` in the current window."""
    _document(key, window_seconds).set({"count": firestore.Increment(1)}, merge=True)
