"""
The one New Zealand snapshot this process holds (research/0008).

Loaded before the service answers its startup probe, so a cold start is paid once
here rather than in every app's process, and reloaded at most hourly so a newly
published snapshot is picked up. A reload holds the lock for its few seconds and,
briefly, two snapshots in memory: chat research/0062 measured that peak at 1.2 GiB,
which is why the service has 2 GiB.
"""

import logging
import threading
import time

from legal_corpus.profile import NEW_ZEALAND
from legal_corpus.snapshot import Corpus

from nz_law_service.constants import REFRESH_SECONDS

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_corpus: Corpus | None = None
_loaded_at = 0.0


def corpus() -> Corpus:
    """The current snapshot, loaded on first use and again once it is an hour old."""
    global _corpus, _loaded_at
    with _lock:
        if _corpus is None or time.monotonic() - _loaded_at >= REFRESH_SECONDS:
            started = time.monotonic()
            _corpus = Corpus(NEW_ZEALAND)
            _loaded_at = time.monotonic()
            logger.info("NZ snapshot %s loaded in %.2fs", _corpus.snapshot, _loaded_at - started)
        return _corpus
