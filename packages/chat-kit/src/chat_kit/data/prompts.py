"""
A user's saved system prompts.

One subcollection per user (`users/{id}/prompts`), which makes ownership a fact
of where the document lives rather than a field to remember to filter on - the
same reasoning that put messages under their conversation.

**A conversation stores the resolved text, not a prompt id.** That is the
decision worth knowing about here. Referencing the prompt by id would be tidier
and is wrong: editing "Research assistant" six months from now would silently
rewrite what every past conversation was told, and a deleted prompt would leave
conversations pointing at nothing. Copying the text at send time means a
conversation is a record of what actually happened.

The consequence to accept is that changing a saved prompt does not change any
conversation already using it - including the open one, until it is re-applied.
That is the correct behaviour and it is also the surprising one, so the UI says
so.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from chat_kit.constants import MAX_PROMPT_CHARS, MAX_PROMPT_NAME_CHARS, MAX_SAVED_PROMPTS
from chat_kit.data.firestore import get_db
from chat_kit.data.users import USERS

PROMPTS = "prompts"

logger = logging.getLogger(__name__)


class PromptLimitReached(Exception):
    """Raised when a user is already at MAX_SAVED_PROMPTS."""


@dataclass(frozen=True)
class SavedPrompt:
    id: str
    name: str
    text: str
    updated_at: datetime | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SavedPrompt":
        return cls(
            id=data["id"],
            name=data.get("name", "Untitled"),
            text=data.get("text", ""),
            updated_at=data.get("updated_at"),
        )

    def as_json(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "text": self.text}


def _collection(user_id: str):
    return get_db().collection(USERS).document(user_id).collection(PROMPTS)


def list_prompts(user_id: str) -> list[SavedPrompt]:
    """Every prompt this user has saved, alphabetically - it is a menu, not a feed."""
    documents = [SavedPrompt.from_dict(d.to_dict()) for d in _collection(user_id).stream()]
    return sorted(documents, key=lambda p: p.name.lower())


def get_prompt(user_id: str, prompt_id: str) -> SavedPrompt | None:
    doc = _collection(user_id).document(prompt_id).get()
    return SavedPrompt.from_dict(doc.to_dict()) if doc.exists else None


def create_prompt(user_id: str, name: str, text: str) -> SavedPrompt:
    """
    Save a new prompt.

    Raises PromptLimitReached rather than silently refusing: a save that appears
    to work and does not is the worst outcome for something someone just typed.
    """
    if len(list_prompts(user_id)) >= MAX_SAVED_PROMPTS:
        raise PromptLimitReached(f"You can save at most {MAX_SAVED_PROMPTS} prompts.")

    prompt_id = str(uuid4())
    data = {
        "id": prompt_id,
        "name": name.strip()[:MAX_PROMPT_NAME_CHARS] or "Untitled",
        "text": text.strip()[:MAX_PROMPT_CHARS],
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    _collection(user_id).document(prompt_id).set(data)
    logger.info("User %s saved prompt %s", user_id, prompt_id)
    return SavedPrompt.from_dict(data)


def update_prompt(
    user_id: str,
    prompt_id: str,
    *,
    name: str | None = None,
    text: str | None = None,
) -> SavedPrompt | None:
    """Rename or rewrite a saved prompt. Returns None if it is not this user's."""
    if get_prompt(user_id, prompt_id) is None:
        return None

    updates: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if name is not None:
        updates["name"] = name.strip()[:MAX_PROMPT_NAME_CHARS] or "Untitled"
    # "" is a meaningful text - an empty prompt means "preamble only" - so this
    # checks for None rather than falsiness.
    if text is not None:
        updates["text"] = text.strip()[:MAX_PROMPT_CHARS]

    _collection(user_id).document(prompt_id).update(updates)
    return get_prompt(user_id, prompt_id)


def delete_prompt(user_id: str, prompt_id: str) -> bool:
    if get_prompt(user_id, prompt_id) is None:
        return False
    _collection(user_id).document(prompt_id).delete()
    logger.info("User %s deleted prompt %s", user_id, prompt_id)
    return True
