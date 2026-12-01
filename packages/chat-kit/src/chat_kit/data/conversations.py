"""
Conversation and message storage.

Messages live in a subcollection of their conversation. That makes ownership a
single parent-document read, deletion a recursive delete rather than a
query-and-batch, and removes the need for a compound index on
(conversation_id, user_id).
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from chat_kit import config, constants, images, workspace_files
from chat_kit.constants import CONVERSATION_PAGE_SIZE
from chat_kit.data import live
from chat_kit.data.firestore import get_db
from chat_kit.data.message_payloads import read_message, write_message
from chat_kit.data.users import USERS
from chat_kit.lazy import firestore
from chat_kit.llm import ChatMessage, ToolCall, ToolResult
from chat_kit.llm.models import ModelSpec

logger = logging.getLogger(__name__)

CONVERSATIONS = "conversations"
MESSAGES = "messages"

# Messages the user typed while a turn was still streaming, waiting for the
# running generator to pick them up. A field on the conversation document
# rather than a subcollection: the drain has to clear it in one write, a
# delete of the conversation takes it with it, and the queue is never more
# than a handful of short strings. See research/0029.
QUEUED = "queued"


@dataclass(frozen=True)
class Conversation:
    id: str
    user_id: str
    name: str
    system_prompt: str
    temperature: float
    model_id: str
    # Reasoning effort, or "" to let the provider use its own default. Stored as
    # the provider's own vocabulary (see ModelSpec.supported_efforts) rather
    # than a normalised enum, because the accepted values differ per provider.
    effort: str = ""
    # Whether this conversation may run code. Off by default, and stored per
    # conversation rather than per user, because it decides which of two fixed
    # tool lists is sent - and the tool list is the front of the cached prompt
    # prefix, so it must not vary within a conversation. Every row written before
    # this field existed reads as False, which is the safe direction.
    # See research/0023.
    code_enabled: bool = False
    # The skills this conversation has loaded (research/0039), in load order.
    # Stored on the conversation rather than derived from its messages because
    # a load is a tool call, and tool calls do not re-enter the model's context
    # here - only `content` does - so the record has to live somewhere the next
    # turn reads. `prompt.build_system_prompt` renders each one's body from this
    # list. A row written before the field existed reads as none loaded.
    skills: tuple[str, ...] = ()
    # Ordering key for the sidebar, and the pagination cursor. Migrated rows
    # always have one; a row predating the field would sort last, not crash.
    updated_at: datetime | None = None
    # The project this conversation belongs to, or None. Set when it is created
    # and never changed: its answers were written against that project's files
    # and instructions, and a thread that could switch would hold a history that
    # no longer explains itself (research/0052, after the clinic app's 0130). Written as
    # None on every conversation outside one, because Firestore cannot match a
    # field that is missing, and the sidebar's query is `project_id == None`.
    project_id: str | None = None
    # What this conversation was told about its project, frozen when it started:
    # name, instructions and the model's PROJECT.md (projects.context_for). Empty
    # outside a project.
    project_context: dict[str, Any] | None = None
    # Frozen at birth, like project instructions. The allow-list is still checked
    # on each request, so a stored group is not a permanent grant.
    tool_groups: tuple[str, ...] = ()
    # Naming is a separate request (0064); old conversations need no naming.
    title_state: str = "done"

    @property
    def workspace_id(self) -> str:
        """The workspace the code tools use: the project's, or this conversation's own."""
        if self.project_id:
            return workspace_files.project_workspace(self.project_id)
        return self.id

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Conversation":
        return cls(
            id=data["id"],
            user_id=data["user_id"],
            name=data.get("name", "New Chat"),
            system_prompt=data.get("system_prompt", ""),
            temperature=float(data.get("temperature", 0.0)),
            model_id=data.get("model_id", ""),
            effort=data.get("effort", ""),
            code_enabled=bool(data.get("code_enabled", False)),
            skills=tuple(data.get("skills") or ()),
            updated_at=data.get("updated_at"),
            project_id=data.get("project_id"),
            project_context=data.get("project_context"),
            tool_groups=tuple(data.get("tool_groups") or ()),
            title_state=data.get("title_state", "done"),
        )


def create_conversation(
    user_id: str,
    name: str,
    system_prompt: str,
    temperature: float,
    model_id: str,
    effort: str = "",
    code_enabled: bool = False,
    project_id: str | None = None,
    project_context: dict[str, Any] | None = None,
    tool_groups: tuple[str, ...] = (),
    title_prompt: str | None = None,
    skills: tuple[str, ...] = (),
) -> Conversation:
    """
    Create a conversation and return it.

    Its loaded skills start as its project's tool groups (each group is a skill) and the
    skills it was started with.
    """
    conversation_id = str(uuid4())
    owner = config.chat_owner(user_id)
    loaded = tuple(dict.fromkeys(tool_groups + skills))
    now = datetime.now(UTC)
    get_db().collection(CONVERSATIONS).document(conversation_id).set(
        {
            "id": conversation_id,
            "user_id": owner,
            "created_by": user_id,
            "name": name,
            "system_prompt": system_prompt,
            "temperature": temperature,
            "model_id": model_id,
            "effort": effort,
            "code_enabled": code_enabled,
            "project_id": project_id,
            "project_context": project_context,
            "tool_groups": list(tool_groups),
            "skills": list(loaded),
            "title_state": "pending" if title_prompt is not None else "done",
            "title_prompt": title_prompt,
            "created_at": now,
            "updated_at": now,
        }
    )
    return Conversation(
        id=conversation_id,
        user_id=owner,
        name=name,
        system_prompt=system_prompt,
        temperature=temperature,
        model_id=model_id,
        effort=effort,
        code_enabled=code_enabled,
        updated_at=now,
        project_id=project_id,
        project_context=project_context,
        tool_groups=tool_groups,
        skills=loaded,
        title_state="pending" if title_prompt is not None else "done",
    )


def get_conversation(conversation_id: str, user_id: str) -> Conversation | None:
    """
    Fetch a conversation, returning None unless this user owns it.

    Ownership is enforced here rather than left to callers, because the previous
    design handed out unfiltered document references and at least one call site
    forgot to check.
    """
    doc = get_db().collection(CONVERSATIONS).document(conversation_id).get()
    if not doc.exists:
        return None
    data = doc.to_dict()
    if data.get("user_id") != config.chat_owner(user_id):
        logger.warning(
            "User %s attempted to access conversation %s owned by %s",
            user_id,
            conversation_id,
            data.get("user_id"),
        )
        return None
    return Conversation.from_dict(data)


def list_conversations(
    user_id: str,
    limit: int | None = CONVERSATION_PAGE_SIZE,
    before: datetime | None = None,
    project_id: str | None = None,
) -> list[Conversation]:
    """
    One page of a user's conversations, most recently updated first.

    Paged rather than unbounded because the 2026-07-18 migration brought in
    ~1500 conversations per user; fetching them all cost ~350 ms per page load
    and built as many DOM nodes. `before` is the `updated_at` of the last row
    the caller already has - pass it to get the next page.

    `project_id` None is the main list, the conversations in no project; an id is
    that project's. Every conversation carries the field (scripts/
    backfill_project_id.py wrote it onto the ones from before research/0052), so
    one query with one composite index serves both. `limit` None is every one,
    for deleting a project.
    """
    query = (
        get_db()
        .collection(CONVERSATIONS)
        .where(filter=firestore.FieldFilter("user_id", "==", config.chat_owner(user_id)))
        .where(filter=firestore.FieldFilter("project_id", "==", project_id))
        .order_by("updated_at", direction=firestore.Query.DESCENDING)
    )
    if before is not None:
        query = query.start_after({"updated_at": before})
    if limit is not None:
        query = query.limit(limit)
    return [Conversation.from_dict(d.to_dict()) for d in query.stream()]


def list_names(user_id: str) -> list[dict[str, Any]]:
    """
    Every conversation this user has, as `{id, name, project_id}`, newest first.

    For the sidebar's search, which filters this list in the browser as the user
    types (research/0054). Firestore has no substring search, and a prefix match
    on the name would miss "tax" in "2026 tax return". A projection keeps it to
    the two fields: ~2,000 rows is tens of kilobytes, read once per search rather
    than once per keystroke. Served by the (user_id, updated_at) index.
    """
    query = (
        get_db()
        .collection(CONVERSATIONS)
        .where(filter=firestore.FieldFilter("user_id", "==", config.chat_owner(user_id)))
        .order_by("updated_at", direction=firestore.Query.DESCENDING)
        .select(["name", "project_id"])
    )
    names = []
    for doc in query.stream():
        data = doc.to_dict()
        names.append(
            {
                "id": doc.id,
                "name": data.get("name", "New Chat"),
                "project_id": data.get("project_id"),
            }
        )
    return names


def update_conversation_settings(
    conversation: Conversation,
    *,
    name: str | None = None,
    system_prompt: str | None = None,
    temperature: float | None = None,
    effort: str | None = None,
    code_enabled: bool | None = None,
) -> None:
    """
    Update the settings a user is allowed to change.

    Only named fields are writable - the previous version passed a
    caller-supplied dict straight to Firestore, which let a user rewrite any
    field on their conversation including `user_id`.

    Takes the `Conversation` rather than an id, because a `Conversation` is
    what `get_conversation` hands only to its owner - so holding one is the
    ownership check. It used to take an id and re-read the document to check
    again, which on a chat request was a second read of a document fetched a
    moment earlier.
    """
    updates: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if name is not None:
        updates["name"] = name[:200]
        # A user's rename always wins, even if a naming request is in flight.
        updates["title_state"] = "done"
    if system_prompt is not None:
        updates["system_prompt"] = system_prompt
    if temperature is not None:
        updates["temperature"] = float(temperature)
    # "" is meaningful here - it clears the effort back to the provider default -
    # so this checks for None rather than falsiness.
    if effort is not None:
        updates["effort"] = effort
    # False is meaningful too: turning the code environment back off.
    if code_enabled is not None:
        updates["code_enabled"] = bool(code_enabled)

    get_db().collection(CONVERSATIONS).document(conversation.id).update(updates)


def save_model_choice(user_id: str, model: ModelSpec, conversation: Conversation | None) -> None:
    """Commit the person's default and, if open, the shared chat's model together."""
    db = get_db()
    batch = db.batch()
    batch.update(db.collection(USERS).document(user_id), {"last_model_id": model.id})
    if conversation is not None:
        updates = {"model_id": model.id}
        if conversation.effort not in model.supported_efforts:
            updates["effort"] = ""
        # This is not a new message: leave the conversation's position in the list alone.
        batch.update(db.collection(CONVERSATIONS).document(conversation.id), updates)
    batch.commit()


def claim_title(conversation: Conversation) -> str | None:
    """Claim one naming call across tabs/instances; return its opening words."""
    db = get_db()
    reference = db.collection(CONVERSATIONS).document(conversation.id)

    @firestore.transactional
    def claim(transaction):
        snapshot = reference.get(transaction=transaction)
        if not snapshot.exists or snapshot.to_dict().get("title_state") != "pending":
            return None
        prompt = snapshot.get("title_prompt")
        transaction.update(reference, {"title_state": "generating"})
        return prompt

    return claim(db.transaction())


def finish_title(conversation: Conversation, name: str | None) -> None:
    """Save a generated title unless the chat was renamed or deleted meanwhile."""
    db = get_db()
    reference = db.collection(CONVERSATIONS).document(conversation.id)

    @firestore.transactional
    def finish(transaction):
        snapshot = reference.get(transaction=transaction)
        if not snapshot.exists or snapshot.to_dict().get("title_state") != "generating":
            return
        updates = {"title_state": "done", "title_prompt": firestore.DELETE_FIELD}
        if name:
            updates["name"] = name[:200]
        # A title is not new activity: leave message ordering/paging untouched.
        transaction.update(reference, updates)

    finish(db.transaction())


def add_skill(conversation_id: str, name: str) -> None:
    """
    Record that a skill is loaded in this conversation, for every turn after this one.

    Written by `load_skill` the moment the load happens rather than when the turn
    is persisted, so a stream that dies after the load still has it - the model
    was handed the body, and forgetting that would have the next turn's prompt
    disagree with what the model was told. `ArrayUnion` makes loading twice a
    no-op. No ownership check, for the reason `add_message` has none: the
    conversation id reaches here from a request that already resolved it for its
    owner.
    """
    get_db().collection(CONVERSATIONS).document(conversation_id).update(
        {"skills": firestore.ArrayUnion([name]), "updated_at": datetime.now(UTC)}
    )


def _delete_files(conversation_id: str) -> None:
    """
    Delete this conversation's files from storage: its workspace and its images.

    Called for every delete, not only for conversations whose code environment is
    currently on. That gate looked like a saving - deletes are deliberately fast
    and unconfirmed (research/0009), and most conversations have no workspace at
    all - but `code_enabled` is a *setting*, not a record of what happened: a
    conversation that ran code and then had the toggle switched off kept its files
    in the bucket forever, and so would every file its user had uploaded. The
    saving was one list_blobs on a prefix that usually returns nothing, against a
    delete the client does not wait for.

    Failure here is logged rather than raised. The conversation and its messages
    are already gone by this point, and refusing to complete the delete because
    the bucket was unreachable would leave the user with a row they cannot
    remove. It is recorded loudly because leftover files are a privacy problem,
    not a tidiness one.
    """
    # Two buckets since research/0044: the workspace is per environment, the
    # images are shared by all of them. An environment with neither configured
    # (every local run) has nothing to delete.
    places = [
        (bucket_name, prefix)
        for bucket_name, prefix in (
            (constants.WORKSPACE_BUCKET, workspace_files.PREFIX),
            (constants.IMAGES_BUCKET, images.PREFIX),
        )
        if bucket_name
    ]
    if not places:
        return

    try:
        from google.cloud import storage

        client = storage.Client()
        blobs = [
            blob
            for bucket_name, prefix in places
            for blob in client.bucket(bucket_name).list_blobs(prefix=f"{prefix}/{conversation_id}/")
        ]
        for blob in blobs:
            blob.delete()
        if blobs:
            logger.info("Deleted %d file(s) for %s", len(blobs), conversation_id)
    except Exception:
        logger.exception(
            "Could not delete the files for %s - some may remain in the bucket",
            conversation_id,
        )


def delete_conversation(conversation_id: str, user_id: str) -> bool:
    """Delete a conversation, every message under it, and its files."""
    if get_conversation(conversation_id, user_id) is None:
        return False

    # One call for the document and every message under it. Firestore leaves a
    # subcollection standing when its parent is deleted, so the messages have to
    # go explicitly; this batches them, where a loop was a round trip each.
    db = get_db()
    db.recursive_delete(db.collection(CONVERSATIONS).document(conversation_id))
    # A turn still running here stops at its next checkpoint rather than
    # spending money on an answer nobody can open (data/live.py).
    live.stop(conversation_id)

    _delete_files(conversation_id)
    return True


def queue_message(conversation_id: str, text: str) -> str | None:
    """
    Hand a message to the turn that is currently streaming, or leave it waiting.

    Returns the entry's id, which the stored message will carry as `queue_id`
    once the generator writes it - that is how a browser that lost the stream
    tells a follow-up that was delivered from one that was not (research/0044).
    None when the queue is already full, which is the only failure the caller
    can do anything about. Ownership is *not* checked here - the caller
    must have verified it, the same bargain get_messages makes.

    The read is only there to enforce the cap; the write itself is an ArrayUnion
    so two tabs queueing at once cannot lose one of the messages.
    """
    doc_ref = get_db().collection(CONVERSATIONS).document(conversation_id)
    doc = doc_ref.get()
    if not doc.exists:
        return None
    if len(doc.to_dict().get(QUEUED) or []) >= constants.MAX_QUEUED_MESSAGES:
        logger.warning("Queue for conversation %s is full; refusing the message", conversation_id)
        return None

    entry_id = uuid4().hex[:12]
    doc_ref.update(
        {QUEUED: firestore.ArrayUnion([{"id": entry_id, "text": text, "at": datetime.now(UTC)}])}
    )
    return entry_id


def take_queued(conversation_id: str, since: datetime) -> list[dict[str, str]]:
    """
    Empty the queue and return the messages queued after `since`, oldest first,
    each as `{"id", "text"}`.

    `since` is when the reading stream opened. Anything older was queued against
    a stream that has since died - its words are already back in the user's
    composer (the client restores them when a stream ends undelivered), so
    delivering them here would say them twice. They are still cleared, because
    the alternative is a document that accumulates them forever.

    Ownership is the caller's business: this is called from inside a generator
    whose conversation was checked in request scope.
    """
    doc_ref = get_db().collection(CONVERSATIONS).document(conversation_id)
    doc = doc_ref.get()
    if not doc.exists:
        return []

    pending = doc.to_dict().get(QUEUED) or []
    if not pending:
        return []

    # Removes exactly the entries read, never the whole field. Clearing it with
    # `[]` lost any follow-up queued between the read above and this write: the
    # ArrayUnion landed, then was overwritten, and the words only came back when
    # the stream ended and the browser returned them to the composer.
    doc_ref.update({QUEUED: firestore.ArrayRemove(pending)})
    return [
        # An entry queued before ids existed has none; it is still delivered.
        {"id": entry.get("id", ""), "text": entry["text"]}
        for entry in pending
        if entry.get("at") and entry["at"] >= since
    ]


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    *,
    thinking: str = "",
    segments: list[dict[str, Any]] | None = None,
    images: list[dict[str, Any]] | None = None,
    queue_id: str = "",
    message_id: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost: float = 0.0,
    created_at: datetime | None = None,
    read_ids: list[str] | None = None,
    stopped: bool = False,
    model_id: str = "",
    effort: str = "",
) -> str:
    """
    Append a message to a conversation and bump its updated_at.

    `segments` is the assistant's answer in arrival order - text and tool calls
    interleaved - and `content` is the same answer flattened to text. Both are
    stored: `content` is what goes back into the model's context and what every
    message before this feature has, while `segments` is only for display. A
    message with no segments renders from `content`, which is what makes the
    change backwards-compatible with ~9,000 already-stored messages.

    `images` are the records of pictures attached to a user turn - the stored
    name, type and size of each, never the bytes, which live in the bucket
    (chat_kit/images.py). They are loaded back by `get_context_messages` and
    linked by the timeline; a message stored before them simply has none.

    `queue_id` is set on a user message that was typed while a turn streamed and
    joined it from the queue - the id `queue_message` returned for it.

    `message_id` is for a caller that has to name the message before it is
    written: a turn tells the browser its user message's id in the first frame,
    so the bubble can offer Edit without a reload. Firestore picks one otherwise.

    `model_id` and `effort` are what an assistant message ran on, shown beside it;
    the conversation's own are only what its next turn will use.

    `created_at` is for a message that belongs earlier than now - a stopped
    turn's answer, which must sort before anything sent after the Stop.
    """
    db = get_db()
    doc_ref = db.collection(CONVERSATIONS).document(conversation_id)
    message_ref = doc_ref.collection(MESSAGES).document(message_id or None)
    # The message and the conversation's `updated_at` in one batch: one round
    # trip rather than two, and never a message without its bump.
    batch = db.batch()
    write_message(
        batch,
        message_ref,
        {
            "id": message_ref.id,
            "role": role,
            "content": content,
            "thinking": thinking,
            "segments": segments or [],
            "read_ids": read_ids or [],
            "stopped": stopped,
            "model_id": model_id,
            "effort": effort,
            "images": images or [],
            "queue_id": queue_id,
            "created_at": created_at or datetime.now(UTC),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost": cost,
        },
    )
    batch.update(doc_ref, {"updated_at": datetime.now(UTC)})
    batch.commit()
    return message_ref.id


def get_messages(conversation_id: str, *, before: datetime | None = None) -> list[dict[str, Any]]:
    """
    Every message in a conversation, oldest first, for display.

    Each carries `id`, the document's own, because migrated messages do not all
    have the field and Edit needs one on every user turn.

    Callers must have verified ownership of the conversation first.
    """
    docs = (
        get_db()
        .collection(CONVERSATIONS)
        .document(conversation_id)
        .collection(MESSAGES)
        .order_by("created_at")
        .stream()
    )
    messages = [{**read_message(d), "id": d.id} for d in docs]
    # An edited turn cannot inherit read history or short forms from the tail it
    # is replacing. Undated migrated messages sort first, as in model context.
    return [
        m
        for m in messages
        if before is None or m.get("created_at") is None or m["created_at"] < before
    ]


def get_message(conversation_id: str, message_id: str) -> dict[str, Any] | None:
    """One message, or None. Callers must have verified ownership, as for get_messages."""
    doc = (
        get_db()
        .collection(CONVERSATIONS)
        .document(conversation_id)
        .collection(MESSAGES)
        .document(message_id)
        .get()
    )
    return {**read_message(doc), "id": doc.id} if doc.exists else None


def delete_messages_from(conversation_id: str, since: datetime) -> int:
    """
    Delete every message created at or after `since`, and return how many.

    This is how an edited message replaces itself and everything after it
    (research/0054): the thread is cut where the edit is and the turn carries on
    from there, so the prompt is unchanged up to that point and the prefix cache
    still holds. Batched because a long tail can be hundreds of messages, and a
    Firestore batch takes at most 500 writes.
    """
    db = get_db()
    docs = list(
        db.collection(CONVERSATIONS)
        .document(conversation_id)
        .collection(MESSAGES)
        .where(filter=firestore.FieldFilter("created_at", ">=", since))
        .stream()
    )
    refs = []
    for doc in docs:
        # An oversized message's parts are a subcollection, which deleting the
        # document alone would leave behind.
        if doc.to_dict().get("payload_parts"):
            db.recursive_delete(doc.reference)
        else:
            refs.append(doc.reference)
    for start in range(0, len(refs), 400):
        batch = db.batch()
        for ref in refs[start : start + 400]:
            batch.delete(ref)
        batch.commit()
    logger.info("Deleted %d message(s) from %s for an edit", len(docs), conversation_id)
    return len(docs)


def get_context_messages(
    conversation_id: str,
    *,
    include_images: bool,
    offered: frozenset[str] = frozenset(),
    before: datetime | None = None,
) -> list[ChatMessage]:
    """
    The whole conversation, oldest first, as the model is sent it.

    Whole, never a window of the latest messages (research/0046). A window of
    40 used to be kept here, and past 40 messages every turn dropped the oldest
    ones - so every turn began its prompt somewhere new, the provider's prefix
    cache missed on the entire conversation, and the model answered from a
    thread whose opening had silently gone. What bounds a conversation now is
    the model's context window, checked in routes/stream.py before a turn is
    sent.

    `include_images` is whether the pictures attached to earlier turns are read
    back from the bucket and carried. It is the model's `supports_images`: a
    model that cannot see them would have them stripped before the request
    anyway, and reading a few hundred kilobytes per picture to throw it away is
    the cost that flag saves. The text of each turn is the same either way - the
    `<file>` note that says an image was attached is part of `content`.

    `offered` is the names of the tools this turn's request carries; a past
    turn's tool calls are replayed under those names only (`to_context`).

    `before` stops the history at a message being edited, which the turn is about
    to delete: everything from it on is replaced, so none of it is context.
    """
    docs = (
        get_db()
        .collection(CONVERSATIONS)
        .document(conversation_id)
        .collection(MESSAGES)
        .order_by("created_at")
        .stream()
    )

    stored: list[tuple[str, dict]] = []
    for d in docs:
        m = read_message(d)
        # A migrated message can have a null `created_at`, which sorts first - so
        # it is always before the edit, never the edit itself.
        if before is not None and m.get("created_at") is not None and m["created_at"] >= before:
            break
        stored.append((d.id, m))

    history: list[ChatMessage] = []
    for (_, m), turns in zip(stored, replay_all(stored, offered), strict=True):
        if include_images and m.get("images") and turns:
            # `image`, not `content`: a walrus in a comprehension binds in the
            # enclosing scope, so naming it `content` replaced the message text
            # with an ImageContent and every turn after a picture 500'd in
            # fits_context (debug/2026-11-08-second-message-with-images).
            loaded = tuple(
                image
                for record in m["images"]
                if (image := images.load(conversation_id, record["name"])) is not None
            )
            turns[-1] = replace(turns[-1], images=loaded)
        history.extend(turns)
    return history


def replay_all(stored: list[tuple[str, dict]], offered: frozenset[str]) -> list[list[ChatMessage]]:
    """
    Each stored `(id, message)`'s context turns, in order: the latest assistant
    message's tool work whole, every older one's compacted (`to_context`).

    Compacting by age changes an answer's bytes once, on the turn after it stops
    being the latest, so the cached prefix up to it still holds; what is re-sent
    uncached is that one answer and what follows it, which is the tail anyway.
    """
    latest = max((i for i, (_, m) in enumerate(stored) if m["role"] == "assistant"), default=-1)
    return [
        to_context(m, message_id, offered, latest=i == latest)
        for i, (message_id, m) in enumerate(stored)
    ]


def to_context(
    message: dict, message_id: str, offered: frozenset[str], *, latest: bool = True
) -> list[ChatMessage]:
    """
    One stored message as the model is sent it: usually one turn, and for an
    assistant message that used tools, the tool loop it ran (research/0074, R2).

    The rule was that only `content` re-enters the context. It predated tools, and
    it meant nothing a turn read or wrote reached the next one: the facts the last
    turn found, the draft it wrote into a file, which files it opened. Every
    revision began by investigating again. So an assistant message whose segments
    hold tool calls is replayed in the native shape the loop itself uses - an
    assistant turn carrying the calls and what was said before them, a tool turn
    with their results, and so on, then the answer - from what is already stored:
    each call's full arguments, and its result's 2,000-character preview, marked
    as one. Nothing new is stored, so a message's size in Firestore (0063) is
    what it was.

    `latest` is whether this is the conversation's most recent answer. Only that
    one is replayed whole; an older one has each preview cut to
    REPLAY_OLDER_PREVIEW_CHARS and each long string argument to
    REPLAY_OLDER_ARGUMENT_CHARS, because its drafts are superseded by the files on
    disk and its findings, if they mattered, are in the answers and notes since.

    Ids are minted from the message id and the call's position, so the history is
    the same bytes every turn and the prefix cache holds. Reasoning, file cards,
    pictures and citation checks are not replayed; a call this turn's request
    does not carry is left out (`tools.as_sent`). A message with no tool calls,
    and any message when nothing is offered, is its `content` exactly as before.
    """
    segments = message.get("segments") or ()
    calls = [s for s in segments if s.get("type") == "tool"] if offered else []
    if message["role"] != "assistant" or not calls:
        parts = [message.get("content") or "", *_app_record(segments)]
        content = "\n\n".join(part for part in parts if part)
        return [ChatMessage(role=message["role"], content=content)] if content else []

    from chat_kit.tools import as_sent  # chat_kit.tools imports this module

    turns: list[ChatMessage] = []
    said: list[str] = []
    pending: list[tuple[ToolCall, ToolResult]] = []

    def close_calls() -> None:
        if pending:
            turns.append(
                ChatMessage(
                    role="assistant",
                    content="\n\n".join(said),
                    tool_calls=tuple(call for call, _ in pending),
                )
            )
            turns.append(
                ChatMessage(role="tool", content="", tool_results=tuple(r for _, r in pending))
            )
            said.clear()
            pending.clear()

    position = 0
    for segment in segments:
        if segment.get("type") == "text":
            # Text after a call is what the model said in its next pass.
            close_calls()
            if segment["text"].strip():
                said.append(segment["text"])
        elif segment.get("type") == "tool":
            arguments = segment.get("arguments") or {}
            if not latest:
                arguments = _compacted(arguments)
            sent = as_sent(segment.get("name", ""), arguments, offered)
            call_id = f"hist-{message_id}-{position}"
            position += 1
            if sent is not None:
                pending.append(
                    (
                        ToolCall(id=call_id, name=sent.name, arguments=sent.arguments),
                        ToolResult(
                            call_id=call_id,
                            name=sent.name,
                            content=_replayed_result(segment, latest),
                        ),
                    )
                )
    close_calls()

    answer = "\n\n".join(part for part in [*said, *_app_record(segments)] if part)
    if not answer and turns:
        # A turn stopped on a call has no answer, and its results would then be
        # merged with the next question into one user message - which Anthropic
        # reads as a tool loop still running, owed a thinking block. So the
        # replay always ends on the assistant's side.
        answer = "[The app's record, not part of the reply: the turn ended here.]"
    if answer:
        turns.append(ChatMessage(role="assistant", content=answer))
    return turns


def _compacted(value):
    """An older turn's arguments with every long string cut, keeping the shape."""
    if isinstance(value, dict):
        return {key: _compacted(item) for key, item in value.items()}
    if isinstance(value, str) and len(value) > constants.REPLAY_OLDER_ARGUMENT_CHARS:
        return (
            f"{value[: constants.REPLAY_OLDER_ARGUMENT_CHARS]}\n[... cut from an older turn's "
            f"replay: {len(value):,} characters in all. Read the file for its current text.]"
        )
    return value


def _replayed_result(segment: dict, latest: bool) -> str:
    """A stored call's result as replayed: its preview, and a note if it is only part."""
    if "characters" not in segment:
        return "[No result was recorded: the turn ended before this call finished.]"
    preview = segment.get("preview", "")
    if not latest:
        preview = preview[: constants.REPLAY_OLDER_PREVIEW_CHARS]
    if segment["characters"] <= len(preview):
        return preview
    return (
        f"{preview}\n\n[A preview from an earlier turn: the first {len(preview):,} of "
        f"{segment['characters']:,} characters. The rest is not kept between turns; run "
        "the call again if you need it.]"
    )


def _app_record(segments) -> list[str]:
    """
    One line per picture an assistant turn made, and per dashboard it shared, for
    the end of its context text.

    The one exception to "only `content` re-enters the context" (research/0059).
    Without it a long image chat's history is a run of replies describing
    pictures with no sign that a tool made them, and the model learns from it to
    describe instead of draw: in the chat behind suggestion 8424d010 the replies
    claiming a picture that was never made went 0, 3, 10, 20 by quarter. It also
    puts the real stored name in front of the model, where it had been inventing
    ones like `gaius_badlands_01.png` for an edit.

    A dashboard is the same case (research/0060): a reply describing sliders,
    with nothing to say a page was built, teaches the next turn to describe one -
    and "make the slider go to 10%" needs the file's real path.

    Built from the stored segments, so it is the same text every turn and the
    prefix cache still hits.
    """
    record = []
    for s in segments:
        if s.get("type") == "image":
            record.append(
                f"[The app's record, not part of the reply: generate_image made `{s['name']}` "
                f"({s['width']}x{s['height']}) from: {s.get('prompt', '')[:120]}]"
            )
        elif s.get("type") == "dashboard":
            record.append(
                f"[The app's record, not part of the reply: share_file showed the dashboard "
                f"`{s['path']}`]"
            )
    return record
