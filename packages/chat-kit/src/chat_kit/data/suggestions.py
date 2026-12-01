"""
What the model could not do, kept where someone will read it.

When an answer is limited by the tools rather than by the question, that fact is
the best available evidence for what to build next - and until now it was thrown
away at the end of the turn. The outstanding list in research/README.md is full
of features guessed at from single transcripts; this is the same information,
counted.

**Deduplication is the model's job, not this module's.** The obvious design runs
a keyword search inside `create` and refuses a near-duplicate. That is wrong
here, and the reason is worth keeping: the duplicates that matter are
*functional* - "I can't run Python" and "no way to check arithmetic" are the same
request in disjoint vocabulary. A keyword matcher fails that in both directions,
missing the duplicate it should catch and blocking a genuinely new suggestion
that happens to share words with an old one.

So the rule is judgement, and the judgement is the model's. What this module does
is give it what it needs to judge well: `search` with no query returns
**everything still in play**, because a complete list is what makes a semantic
comparison possible at all.

**Still in play is open, planned and declined, and never done** - ported from
the clinic app's research/0192, where built rows had grown to 84% of a 32 kB list. A
built gap needs no defending against a duplicate: if the model hits it again,
either it was not built right or the model cannot find what was built, and a
fresh suggestion is the right signal for both. A declined gap is the opposite -
the reason not to build it is exactly what stops it being raised again - so it
goes to the model as one line and its `verdict`, the sentence a person wrote
when declining it. See research/0055.

The human is the backstop. `merge` exists because a model that has been away for
a week will not recognise its own paraphrase, and folding two rows together is a
five-second job where preventing them was a guessing game.

One privacy note, because this is a multi-user app and wasn't one when the
research directory was written: `example_question` is a user's own words, stored
in a collection only the admin can read. It is deliberately the question and not
the conversation.
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from chat_kit import lazy
from chat_kit.data.firestore import get_db

logger = logging.getLogger(__name__)

SUGGESTIONS = "suggestions"

# Statuses. Set by a person in the admin console, never by the model: whether
# something is worth building is not a judgement the thing asking for it makes.
OPEN = "open"
PLANNED = "planned"
DONE = "done"
DECLINED = "declined"
STATUSES = (OPEN, PLANNED, DONE, DECLINED)

# The whole list goes to the model on a search with no query. This is the point
# at which that stops being reasonable and the default has to become a real
# query - at which point the deduplication argument above needs revisiting too.
FULL_LIST_LIMIT = 60

# Keeps one suggestion from growing without bound as the same gap is hit again
# and again.
MAX_EXAMPLES = 12
FEEDBACK_TEXT_CHARS = 4000

# Words that carry no signal in a query. Without this, a search for "what could
# not be read" matches every suggestion whose example contains "what" - which is
# most of them, since these are all questions. The list is short on purpose: this
# search narrows a long list, it does not decide what is a duplicate.
# fmt: off
STOPWORDS = frozenset((
    "the", "and", "for", "you", "your", "our", "are", "was", "were", "what", "which", "who",
    "whom", "when", "where", "how", "why", "can", "could", "would", "should", "does", "did",
    "have", "has", "had", "with", "without", "from", "into", "about", "there", "their", "that",
    "this", "these", "those", "any", "all", "some", "more", "most", "show", "tell", "give",
    "need", "want", "able", "unable", "not",
))
# fmt: on


def _collection():
    return get_db().collection(SUGGESTIONS)


def _document(data: dict[str, Any], doc_id: str) -> dict[str, Any]:
    """One stored suggestion, as everything above this module sees it."""
    updated = data.get("updated_at")
    return {
        "id": doc_id,
        "title": data.get("title", ""),
        "missing": data.get("missing", ""),
        "example_questions": data.get("example_questions", []),
        "status": data.get("status", OPEN),
        # Why a person declined it, in one sentence; what the model reads in place
        # of the description once it is declined. Empty for every other status.
        "verdict": data.get("verdict", ""),
        "times_raised": data.get("times_raised", 1),
        "raised_by": data.get("raised_by", []),
        "conversations": data.get("conversations", []),
        "created_at": data.get("created_at"),
        "updated_at": updated,
        "page": data.get("page", ""),
        "page_title": data.get("page_title", ""),
        "reported_answer": data.get("reported_answer", ""),
        "done_by": data.get("done_by", ""),
        "done_at": data.get("done_at"),
    }


def list_all() -> list[dict[str, Any]]:
    """
    Every suggestion, most recently updated first.

    No `where` and no composite index: this collection is tens of rows and is
    read whole by both the model and the admin console.
    """
    documents = [_document(doc.to_dict() or {}, doc.id) for doc in _collection().stream()]
    return sorted(
        documents,
        key=lambda s: s["updated_at"] or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )


def search(query: str = "") -> list[dict[str, Any]]:
    """
    Suggestions still in play matching `query`, or all of them when it is empty.

    Done ones are left out: the model never needs them (see the module
    docstring), and the admin console reads `list_all` instead.

    Matching is a plain substring test over the title and description, not
    private examples. It is deliberately dumb, because it is not what stops duplicates -
    see the module docstring. It exists so a long list can be narrowed once there
    is one.
    """
    everything = [s for s in list_all() if s["status"] != DONE]
    if not query.strip():
        return everything[:FULL_LIST_LIMIT]

    words = [w.strip(".,?!'\"") for w in query.lower().split()]
    words = [w for w in words if len(w) > 2 and w not in STOPWORDS]
    if not words:
        return everything[:FULL_LIST_LIMIT]

    matches = [
        suggestion
        for suggestion in everything
        if any(word in f"{suggestion['title']} {suggestion['missing']}".lower() for word in words)
    ]
    return matches[:FULL_LIST_LIMIT]


def get(suggestion_id: str) -> dict[str, Any] | None:
    doc = _collection().document(suggestion_id).get()
    return _document(doc.to_dict() or {}, doc.id) if doc.exists else None


def open_items() -> list[dict[str, Any]]:
    """The actionable backlog, for an app's briefing or an authorised agent."""
    return [item for item in list_all() if item["status"] in (OPEN, PLANNED)]


def feedback_title(text: str) -> str:
    """Name a free-form note after its first nonempty line."""
    return text.strip().splitlines()[0][:200]


def submit(text: str, username: str, *, page: str = "", page_title: str = "") -> dict[str, Any]:
    """Put a person's or an external agent's free-form note on the same backlog."""
    text = text.strip()
    if not text or len(text) > FEEDBACK_TEXT_CHARS:
        raise ValueError(f"Feedback must be between 1 and {FEEDBACK_TEXT_CHARS} characters.")
    return create(feedback_title(text), text, "", username, "", page=page, page_title=page_title)


def import_legacy(db, collection: str, convert) -> int:
    """Copy old rows by id without overwriting newer triage on a rerun."""
    copied = 0
    for source in db.collection(collection).stream():
        try:
            db.collection(SUGGESTIONS).document(source.id).create(convert(source.to_dict()))
        except lazy.google_exceptions.AlreadyExists:
            continue
        copied += 1
    return copied


def create(
    title: str,
    missing: str,
    example_question: str,
    username: str,
    conversation_id: str,
    *,
    page: str = "",
    page_title: str = "",
) -> dict[str, Any]:
    """
    Record a new suggestion.

    Written by the model's `log_suggestion` tool from inside a conversation, and
    by the admin console for something a person noticed - a request made in
    person, or a gap the model did not think to log. The console has no
    conversation to attribute it to, so `conversation_id` may be empty.
    """
    suggestion_id = uuid4().hex[:8]
    now = datetime.now(UTC)
    payload = {
        "title": title.strip()[:200],
        "missing": missing.strip(),
        "example_questions": [example_question.strip()] if example_question.strip() else [],
        "status": OPEN,
        "times_raised": 1,
        "raised_by": [username],
        "conversations": [conversation_id] if conversation_id else [],
        "created_at": now,
        "updated_at": now,
    }
    if page.startswith("/") and not page.startswith("//") and "\\" not in page:
        payload["page"] = page[:500]
        payload["page_title"] = page_title[:200]
    _collection().document(suggestion_id).set(payload)
    logger.info("New suggestion %s from %s: %s", suggestion_id, username, title)
    return _document(payload, suggestion_id)


def update(
    suggestion_id: str,
    username: str,
    conversation_id: str,
    example_question: str | None = None,
    missing: str | None = None,
) -> dict[str, Any] | None:
    """
    Add an example or refine the description of an existing suggestion.

    Returns None for an id that does not exist, so the caller can tell the model
    it got the id wrong rather than silently writing nothing.

    `times_raised` increments here and only here: it counts how often the gap was
    actually hit, which is the number that decides what gets built.
    """
    reference = _collection().document(suggestion_id)
    document = reference.get()
    if not document.exists:
        return None

    data = document.to_dict() or {}
    examples = list(data.get("example_questions", []))
    if example_question and example_question.strip() not in examples:
        examples = (examples + [example_question.strip()])[-MAX_EXAMPLES:]

    payload: dict[str, Any] = {
        "example_questions": examples,
        "times_raised": data.get("times_raised", 1) + 1,
        "raised_by": sorted(set(data.get("raised_by", []) + [username])),
        "conversations": (data.get("conversations", []) + [conversation_id])[-MAX_EXAMPLES:],
        "updated_at": datetime.now(UTC),
    }
    if missing and missing.strip():
        payload["missing"] = missing.strip()

    reference.set(payload, merge=True)
    logger.info("Suggestion %s raised again by %s", suggestion_id, username)
    return _document({**data, **payload}, suggestion_id)


def set_status(suggestion_id: str, status: str, verdict: str = "", *, username: str = "") -> bool:
    """
    A person's judgement on whether this gets built. Not reachable by the model.

    Resolution text is optional; an empty field on a repeat does not clear it.
    """
    if status not in STATUSES:
        raise ValueError(f"{status!r} is not one of {STATUSES}")
    if not _collection().document(suggestion_id).get().exists:
        return False
    now = datetime.now(UTC)
    payload: dict[str, Any] = {"status": status, "updated_at": now}
    if status != OPEN and verdict.strip():
        payload["verdict"] = verdict.strip()
    if status == DONE and username:
        payload.update(done_by=username, done_at=now)
    _collection().document(suggestion_id).set(payload, merge=True)
    logger.info("Suggestion %s marked %s", suggestion_id, status)
    return True


def edit_text(suggestion_id: str, text: str) -> bool:
    """Correct the text without counting it as another report."""
    text = text.strip()
    if not text or len(text) > FEEDBACK_TEXT_CHARS:
        raise ValueError(f"Feedback must be between 1 and {FEEDBACK_TEXT_CHARS} characters.")
    reference = _collection().document(suggestion_id)
    if not reference.get().exists:
        return False
    reference.update(
        {"title": feedback_title(text), "missing": text, "updated_at": datetime.now(UTC)}
    )
    return True


def merge(source_id: str, target_id: str) -> dict[str, Any] | None:
    """
    Fold one suggestion into another and delete the source.

    The backstop for functional duplicates the model did not recognise. Examples,
    raised-by and the raise count all carry across - the count especially, or
    merging would quietly discard the evidence that a gap was hit twice.
    """
    if source_id == target_id:
        return None

    source = _collection().document(source_id).get()
    target_reference = _collection().document(target_id)
    target = target_reference.get()
    if not source.exists or not target.exists:
        return None

    source_data = source.to_dict() or {}
    target_data = target.to_dict() or {}

    examples = list(target_data.get("example_questions", []))
    for example in source_data.get("example_questions", []):
        if example not in examples:
            examples.append(example)

    payload = {
        "example_questions": examples[-MAX_EXAMPLES:],
        "times_raised": target_data.get("times_raised", 1) + source_data.get("times_raised", 1),
        "raised_by": sorted(
            set(target_data.get("raised_by", []) + source_data.get("raised_by", []))
        ),
        "updated_at": datetime.now(UTC),
    }
    target_reference.set(payload, merge=True)
    _collection().document(source_id).delete()
    logger.info("Merged suggestion %s into %s", source_id, target_id)
    return _document({**target_data, **payload}, target_id)


def delete(suggestion_id: str) -> bool:
    """Remove a suggestion outright, for one logged in error."""
    if not _collection().document(suggestion_id).get().exists:
        return False
    _collection().document(suggestion_id).delete()
    logger.info("Deleted suggestion %s", suggestion_id)
    return True
