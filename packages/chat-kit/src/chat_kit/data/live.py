"""
The turn that is streaming right now, as far as anyone other than its own
connection can see it.

A turn's answer used to exist in exactly two places: the SSE connection writing
it, and - once the turn was over - its stored message. Nothing in between. That
was fine on the assumption the rest of the design was built on, that a browser
which goes away takes its turn with it: the generator sees `GeneratorExit`,
persists what it had, and the browser's recovery reloads it.

**Cloud Run does not tell the container when the browser goes away.** In thirty
days of logs - phones backgrounded mid-answer, Stop pressed, tabs closed - the
disconnect branch in turn.py never ran once, while a local gunicorn
takes it within half a second of the client dropping. The front end keeps the
upstream connection open and drains it, so every turn runs to the end. See
research/0044.

So a browser that lost its connection and came back found the conversation
ending on its own question, with the answer still being written somewhere it
could not see - "no model stream, no loading icon or anything" - and the Stop
button only ever stopped the *drawing*: the model finished the answer and billed
it anyway.

This module is the missing middle. The running generator writes a snapshot of
the answer so far here every couple of seconds, a browser that was not there for
the start reads it back, and the document's existence is the turn's liveness:

- **`checkpoint` is also the stop check.** It is an `update`, which requires the
  document to exist, so a Stop - which deletes it - reaches the generator as the
  next checkpoint failing. One round trip does both jobs, where a write plus a
  read of a separate flag would be two on every checkpoint of every turn.
- **`finish` runs after the answer is persisted**, never before, so a browser
  that sees the turn end always finds its message when it reloads.
- **A record belongs to the turn that started it.** Every write the turn makes
  carries the document's last update time as a precondition, and gets the new
  one back. Without that, a Stop that lands while the model is silent - it is
  only heard at the next event - left the conversation looking idle, the next
  message's `start` re-created the record, and the stopped turn's checkpoints
  succeeded again: two turns ran side by side for eleven minutes, and the first
  only ended when the second's `finish` deleted the record they shared
  (debug/2026-10-28). With the precondition, a replaced record stops the old
  turn exactly as a deleted one does, and `finish` cannot delete a record that
  is no longer its own.

One document per conversation, keyed by its id: this relies on the one-stream-
per-conversation invariant the queue already assumes (research/0029).

A turn in a project also records the project, because the conversations in a
project share one workspace and the sandbox's sync assumes one writer at a time
(research/0052). `busy_in_project` is how a second turn finds the first.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from chat_kit import constants
from chat_kit.data.firestore import get_db
from chat_kit.data.live_segments import bounded_segments
from chat_kit.lazy import firestore, google_exceptions

logger = logging.getLogger(__name__)

LIVE_TURNS = "live_turns"


def _document(conversation_id: str):
    return get_db().collection(LIVE_TURNS).document(conversation_id)


def start(conversation_id: str, project_id: str | None = None) -> datetime:
    """
    Announce a turn: it exists, and so far it has said nothing.

    Returns the record's version - its update time - which the turn passes to
    every later write as proof the record is still its own.
    """
    now = datetime.now(UTC)
    written = _document(conversation_id).set(
        {
            "started_at": now,
            "updated_at": now,
            "part": 0,
            "segments": [],
            "project_id": project_id,
        }
    )
    return written.update_time


def busy_in_project(project_id: str, conversation_id: str) -> bool:
    """
    Whether another conversation in this project has a turn running.

    A stale record - an instance that died mid-turn - does not count, by the same
    rule `get` applies, or one crash would lock the project for good. A single
    field equality needs no composite index. Checked before a turn starts and not
    atomically with it; two turns started in the same second in two tabs could
    both pass, which is a person racing themselves and not worth a transaction.
    """
    cutoff = datetime.now(UTC) - timedelta(seconds=constants.LIVE_TURN_STALE_SECONDS)
    records = (
        get_db()
        .collection(LIVE_TURNS)
        .where(filter=firestore.FieldFilter("project_id", "==", project_id))
        .stream()
    )
    return any(
        record.id != conversation_id and (record.to_dict() or {}).get("updated_at", cutoff) > cutoff
        for record in records
    )


def checkpoint(
    conversation_id: str, version: datetime, part: int, segments: list[dict]
) -> datetime | None:
    """
    Record the answer so far. Returns the record's new version, or None if the
    turn has been stopped - its record deleted, or replaced by another turn's.

    `part` counts the assistant messages this turn has already closed - a
    queued follow-up splits the turn (research/0029), and a browser watching it
    reloads the conversation when the count moves, to pick up the closed message
    and the follow-up after it.
    """
    # A missing document fails the precondition too, so this one error is both
    # a Stop and a record another turn has taken over.
    try:
        written = _document(conversation_id).update(
            {"updated_at": datetime.now(UTC), "part": part, "segments": bounded_segments(segments)},
            option=get_db().write_option(last_update_time=version),
        )
    except google_exceptions.FailedPrecondition:
        logger.info("Live turn for %s is gone or replaced; stopping", conversation_id)
        return None
    return written.update_time


def finish(conversation_id: str, version: datetime) -> None:
    """
    The turn is over and its answer is stored: remove its record, if it is still
    its own. A record another turn has started since is left alone.
    """
    try:
        _document(conversation_id).delete(option=get_db().write_option(last_update_time=version))
    except google_exceptions.FailedPrecondition:
        logger.info("Live turn for %s already gone or replaced; leaving it", conversation_id)


def stop(conversation_id: str) -> bool:
    """
    Ask the running turn to end at its next checkpoint, by deleting its record.
    Also how deleting a conversation stops its turn.

    Returns whether there was a turn to stop. The browser sends a Stop only once
    the turn's first frame has arrived, which is after `start`, so False means
    the turn has already ended. Ownership is the caller's business.
    """
    document = _document(conversation_id)
    if not document.get().exists:
        return False
    document.delete()
    logger.info("Stop requested for the live turn in %s", conversation_id)
    return True


def get(conversation_id: str) -> dict[str, Any] | None:
    """
    The answer so far, for a browser that was not there when it started.

    None when there is no turn - and when there is a record nobody has touched
    for LIVE_TURN_STALE_SECONDS, which is what an instance that died mid-turn
    leaves behind. Nothing would ever clear it, and a spinner that never ends is
    the bug this module exists to fix.
    """
    snapshot = _document(conversation_id).get()
    if not snapshot.exists:
        return None

    data = snapshot.to_dict() or {}
    updated = data.get("updated_at")
    if updated is None or datetime.now(UTC) - updated > timedelta(
        seconds=constants.LIVE_TURN_STALE_SECONDS
    ):
        return None

    return {
        "part": data.get("part", 0),
        "segments": data.get("segments", []),
        "updated_at": updated.isoformat(),
    }
