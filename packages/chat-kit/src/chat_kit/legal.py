"""Lazy NZ reader state and citation checks; no heavy imports on ordinary chats."""

import logging
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import urlencode

if TYPE_CHECKING:
    from legal_corpus.snapshot import Corpus

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 3600
_lock = threading.Lock()
_corpus: "Corpus | None" = None
_loaded_at = 0.0


def corpus() -> "Corpus":
    """Load current.json on first use and hourly; share one reader across threads."""
    from legal_corpus.profile import NEW_ZEALAND
    from legal_corpus.snapshot import Corpus

    global _corpus, _loaded_at
    with _lock:
        if _corpus is None or time.monotonic() - _loaded_at >= REFRESH_SECONDS:
            started = time.monotonic()
            _corpus = Corpus(NEW_ZEALAND)
            _loaded_at = time.monotonic()
            logger.info("NZ snapshot %s loaded in %.2fs", _corpus.snapshot, _loaded_at - started)
        return _corpus


def check_messages(conversation_id: str, messages: list[dict]) -> list[dict | None]:
    """Check answers in order, with read history; a failure is visibly unchecked."""
    if not any(message["role"] == "assistant" for message in messages):
        return [None] * len(messages)
    from legal_corpus.verify import check_conversation

    try:
        nz = corpus()
        checked = check_conversation(nz, messages)
    except Exception:
        # This is a user-facing boundary: preserve the paid answer, but never
        # mistake a failed checker for an answer with no problems.
        logger.exception("NZ citation checks failed for %s", conversation_id)
        return [
            {"type": "citation_check", "status": "failed", "citations": []}
            if m["role"] == "assistant"
            else None
            for m in messages
        ]
    results = []
    for message, citations in zip(messages, checked, strict=True):
        if message["role"] != "assistant":
            results.append(None)
            continue
        rows = []
        for citation in citations or ():
            row = citation.as_dict()
            # Where the citation ends, so the browser can mark it in place. Counted
            # in UTF-16 units because that is how JavaScript indexes a string; an
            # emoji earlier in the answer would otherwise put every mark off by one.
            before = message["content"][: citation.end]
            row["end"] = len(before.encode("utf-16-le")) // 2
            # Reader URLs in a corpus profile belong to the tutor. Chat has an
            # owned-conversation source route instead; never send broken links.
            reference = citation.target or ""
            if citation.kind == "case" and citation.covered:
                reference += f" at [{citation.covered[0]}]"
            row["link"] = (
                f"/api/conversations/{conversation_id}/law?" + urlencode({"citation": reference})
                if citation.target
                else None
            )
            rows.append(row)
        results.append(
            {
                "type": "citation_check",
                "status": "unchecked" if message.get("stopped") else "checked",
                "snapshot": nz.snapshot,
                "citations": rows,
            }
        )
    return results


def checked_segments(message: dict, result: dict | None) -> list[dict]:
    """Replace a stored check with today's result without changing model text."""
    segments = [s for s in message.get("segments", []) if s["type"] != "citation_check"]
    if not segments and message.get("content"):
        segments = [{"type": "text", "text": message["content"]}]
    return segments + ([result] if result else [])
