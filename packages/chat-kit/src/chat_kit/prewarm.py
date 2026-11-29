"""
What the first requests of a cold instance will need, loaded while the browser draws
the page (research/0076 D3).

The shell needs no database, so the Firestore client, its channel and its token would
otherwise be paid for by the first API call, and the provider SDKs by the first
message. This is not work a request waits on: a request that gets there first imports
the same thing under the same lock. It finishes or is abandoned; nothing depends on it.
"""

import logging
import threading
import time

from chat_kit.data.firestore import get_db
from chat_kit.lazy import load_anthropic, load_openai

logger = logging.getLogger(__name__)


def _prewarm() -> None:
    started = time.monotonic()
    try:
        # A document that need not exist: what matters is the channel and the token.
        get_db().collection("users").document("prewarm").get()
        database = time.monotonic()
        load_openai()
        load_anthropic()
    except Exception:
        # A thread of its own has nobody to raise to, and the first request will
        # meet the same failure where it can be reported.
        logger.exception("Prewarming failed")
        return
    logger.info(
        "Prewarmed: database in %.2fs, provider SDKs in %.2fs",
        database - started,
        time.monotonic() - database,
    )


def start() -> None:
    threading.Thread(target=_prewarm, name="prewarm", daemon=True).start()
