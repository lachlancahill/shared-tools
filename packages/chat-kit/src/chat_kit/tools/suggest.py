"""
The tools the model uses to record what it could not do.

Three of them, and the deduplication between them is **instructional** - the
`feedback` skill (chat_kit/skills.py), which carries these tools, tells the model
to search first and to update rather than duplicate. `data/suggestions.py`
explains at length why that is the right way round and why the structural
version was wrong; the short form is that "same request, different words" is a
semantic judgement and the model is the only component that can make one.

What supports the instruction is the shape of `search_suggestions`: with no query
it returns the whole list still in play, so the model compares against everything
rather than against whatever a keyword happened to hit. A declined row is one
line, its reason, because the reason is all that stops it coming back, and a
built one is not listed at all (research/0055).

These are the only tools that write anything, which is why they are also the only
ones taking a ToolContext. Everything they record about who asked comes from
there rather than from the model, so a suggestion cannot be attributed to someone
else by a model that got creative with its arguments.
"""

import logging
from typing import Any

from chat_kit.data import suggestions
from chat_kit.data.suggestions import DECLINED

logger = logging.getLogger(__name__)

SEARCH_SUGGESTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": (
                "Words to match, or leave empty to list every suggestion. Empty is "
                "usually right - there are few enough to read them all."
            ),
        }
    },
}

LOG_SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "A short name for the gap, e.g. 'No way to run code'.",
        },
        "missing": {
            "type": "string",
            "description": (
                "What tool or capability is missing, in one or two sentences. Describe "
                "the gap, not the question that hit it."
            ),
        },
        "example_question": {
            "type": "string",
            "description": "The question that could not be answered, in the user's words.",
        },
    },
    "required": ["title", "missing", "example_question"],
}

UPDATE_SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "suggestion_id": {
            "type": "string",
            "description": "The id from search_suggestions.",
        },
        "example_question": {
            "type": "string",
            "description": "Another question this would have answered.",
        },
        "missing": {
            "type": "string",
            "description": "A better description of the gap, if the existing one is vague.",
        },
    },
    "required": ["suggestion_id"],
}


def _format(suggestion: dict[str, Any]) -> str:
    """One suggestion as the model reads it: id first, because it is the handle."""
    line = (
        f"- **{suggestion['id']}** · {suggestion['title']} "
        f"({suggestion['status']}, raised {suggestion['times_raised']}x)"
    )
    if suggestion["status"] == DECLINED:
        return f"{line}: {suggestion['verdict'] or 'declined, no reason recorded.'}"
    if suggestion["missing"]:
        line += f"\n  {suggestion['missing']}"
    if suggestion["example_questions"]:
        line += "\n  e.g. " + "; ".join(f'"{e}"' for e in suggestion["example_questions"][:3])
    return line


def search_suggestions(query: str = "", *, context) -> str:
    """List what is already recorded, so the model can tell whether this gap is known."""
    found = suggestions.search(query)
    if not found:
        if not query:
            return (
                "Nothing is open, planned or declined. If you have hit a limit, log_suggestion it."
            )
        return (
            f"Nothing matching {query!r}. There may still be a related one - call "
            "search_suggestions with no query to see them all."
        )
    # Said, so a gap that was built and is not listed reads as built rather than
    # as forgotten.
    return (
        "Open and planned suggestions in full, declined ones with the reason. Ones "
        "already built are not listed.\n\n" + "\n".join(_format(s) for s in found)
    )


def log_suggestion(title: str, missing: str, example_question: str, *, context) -> str:
    """Record a new gap in the tools or the environment."""
    created = suggestions.create(
        title,
        missing,
        example_question,
        username=context.username,
        conversation_id=context.conversation_id,
    )
    return (
        f"Recorded as suggestion {created['id']}. If you later find this is the same as "
        "an existing one, update that one instead."
    )


def update_suggestion(
    suggestion_id: str,
    example_question: str = "",
    missing: str = "",
    *,
    context,
) -> str:
    """Add an example to an existing gap, and count it as raised again."""
    updated = suggestions.update(
        suggestion_id,
        username=context.username,
        conversation_id=context.conversation_id,
        example_question=example_question or None,
        missing=missing or None,
    )
    if updated is None:
        return (
            f"There is no suggestion {suggestion_id!r}. Call search_suggestions to see the "
            "real ids, or log_suggestion if this gap is genuinely new."
        )
    return f"Updated suggestion {updated['id']} - now raised {updated['times_raised']} times."
