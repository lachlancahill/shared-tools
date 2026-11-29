"""
NZ law through the shared service (shared-tools research/0008): client and citation check.

An app with a corpus of its own checks answers itself (`AppConfig.check_answers`,
shared-tools 0011 D1), merging NZ's in as it needs; this module shows either check the
same way.
"""

import logging
from functools import cache
from urllib.parse import urlencode

from nz_law.client import NZLaw

from chat_kit import config, constants, tool_groups

logger = logging.getLogger(__name__)


# What the browser is sent of each citation the service checked, as the corpus
# library's `Citation.as_dict` gives them; the rest (offsets, units) stay here.
CITATION_FIELDS = ("text", "kind", "target", "name", "link", "status", "badges")


@cache
def service() -> NZLaw:
    """The NZ law service this deployment calls (`NZ_LAW_URL`, required by `nz-law`)."""
    return NZLaw(constants.NZ_LAW_URL)


def checks_answers(groups: tuple[str, ...]) -> bool:
    """Whether a conversation's answers are checked: the app checks its own, or NZ law is on."""
    return config.current().check_answers is not None or tool_groups.NZ_LAW in groups


def check_messages(conversation_id: str, messages: list[dict]) -> list[dict | None]:
    """Check answers in order, with read history; a failure is visibly unchecked."""
    if not any(message["role"] == "assistant" for message in messages):
        return [None] * len(messages)
    own = config.current().check_answers
    try:
        snapshot, checked = own(messages) if own else service().check(messages)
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
            row = {k: citation[k] for k in CITATION_FIELDS}
            # Where the citation ends, so the browser can mark it in place. Counted
            # in UTF-16 units because that is how JavaScript indexes a string; an
            # emoji earlier in the answer would otherwise put every mark off by one.
            before = message["content"][: citation["end"]]
            row["end"] = len(before.encode("utf-16-le")) // 2
            # Reader URLs in a corpus profile are the tutor's pages: an app checking its
            # own answers has them. Any other has the owned-conversation source route
            # instead; never send broken links.
            if not own:
                row["link"] = _source_link(conversation_id, citation)
            rows.append(row)
        results.append(
            {
                "type": "citation_check",
                "status": "unchecked" if message.get("stopped") else "checked",
                "snapshot": snapshot,
                "citations": rows,
            }
        )
    return results


def _source_link(conversation_id: str, citation: dict) -> str | None:
    """The kit's own page for an NZ source an answer cited, served as plain text."""
    if not citation["target"]:
        return None
    reference = citation["target"]
    if citation["kind"] == "case" and citation["covered"]:
        reference += f" at [{citation['covered'][0]}]"
    return f"/api/conversations/{conversation_id}/law?" + urlencode({"citation": reference})


def checked_segments(message: dict, result: dict | None) -> list[dict]:
    """Replace a stored check with today's result without changing model text."""
    segments = [s for s in message.get("segments", []) if s["type"] != "citation_check"]
    if not segments and message.get("content"):
        segments = [{"type": "text", "text": message["content"]}]
    return segments + ([result] if result else [])
