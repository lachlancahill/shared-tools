"""
User accounts and spend tracking.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from flask_login import UserMixin

from chat_kit.constants import ADMIN_USERNAME, MAX_PROFILE_CHARS
from chat_kit.data.firestore import get_db
from chat_kit.lazy import firestore

logger = logging.getLogger(__name__)

USERS = "users"
USAGE_LOG = "usage_log"


class User(UserMixin):
    """A user account, including their spend and remembered chat settings."""

    def __init__(self, data: dict[str, Any]):
        self.id: str = data["id"]
        self.username: str = data["username"]
        self.password_hash: str = data.get("password", "")
        self.usage_cap: float = float(data.get("usage_cap", 0.0))
        self.estimated_cost: float = float(data.get("estimated_cost", 0.0))
        self.prompt_tokens: int = int(data.get("prompt_tokens", 0))
        self.completion_tokens: int = int(data.get("completion_tokens", 0))
        # The last model picked and other settings last sent, for new chats.
        self.last_model_id: str | None = data.get("last_model_id")
        self.last_temperature: float | None = data.get("last_temperature")
        self.last_system_prompt: str | None = data.get("last_system_prompt")
        # The effort last sent on each model, by model id: levels differ between
        # models, so one remembered level would not fit the next model picked.
        # "" is "Default", remembered like any level.
        self.last_efforts: dict[str, str] = data.get("last_efforts") or {}
        # "About you": the user's own words, sent to every conversation they have
        # (prompt.build_system_prompt). Empty for anyone who has not written one.
        self.profile: str = data.get("profile", "")

    @property
    def is_over_cap(self) -> bool:
        return self.usage_cap > 0 and self.estimated_cost >= self.usage_cap

    @property
    def usage_percentage(self) -> int:
        if not self.usage_cap:
            return 0
        return min(100, round(self.estimated_cost / self.usage_cap * 100))

    @property
    def is_admin(self) -> bool:
        """Whether this user may reach the admin console."""
        return self.username == ADMIN_USERNAME

    @classmethod
    def get_by_id(cls, user_id: str) -> "User | None":
        doc = get_db().collection(USERS).document(user_id).get()
        return cls(doc.to_dict()) if doc.exists else None

    @classmethod
    def from_iap(cls, email: str) -> "User":
        """
        The user IAP named, made on their first visit (shared-tools 0009).

        Made with `create`, which fails if the document exists, so two cold instances
        serving the same first visit cannot overwrite each other: the loser reads the
        winner's document.
        """
        from google.api_core.exceptions import AlreadyExists

        user = cls.get_by_id(email)
        if user is not None:
            return user
        data = {"id": email, "username": email, "created_at": datetime.now(UTC)}
        ref = get_db().collection(USERS).document(email)
        try:
            ref.create(data)
        except AlreadyExists:
            return cls(ref.get().to_dict())
        return cls(data)

    @classmethod
    def get_by_username(cls, username: str) -> "User | None":
        docs = (
            get_db()
            .collection(USERS)
            .where(filter=firestore.FieldFilter("username", "==", username.lower()))
            .limit(1)
            .stream()
        )
        for doc in docs:
            return cls(doc.to_dict())
        return None

    @classmethod
    def create(cls, username: str, password_hash: str, usage_cap: float) -> "User":
        doc_ref = get_db().collection(USERS).document()
        data = {
            "id": doc_ref.id,
            "username": username.lower(),
            "password": password_hash,
            "usage_cap": usage_cap,
            "estimated_cost": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "created_at": datetime.now(UTC),
        }
        doc_ref.set(data)
        return cls(data)

    @classmethod
    def list_all(cls) -> list["User"]:
        """
        Every account, ordered by username, for the admin console.

        Deliberately unpaged: this is 21 accounts and grows only when someone is
        handed the signup secret, so the page size problem the conversation list
        has (~1500 rows per user) does not arise here.
        """
        docs = get_db().collection(USERS).order_by("username").stream()
        return [cls(d.to_dict()) for d in docs]

    def set_usage_cap(self, usage_cap: float) -> None:
        """
        Change this user's spend cap.

        The cap could previously only be set at signup, so lifting it for a user
        who had hit theirs meant editing Firestore by hand.
        """
        self.usage_cap = usage_cap
        get_db().collection(USERS).document(self.id).update({"usage_cap": usage_cap})
        logger.info("Usage cap for %s set to %.2f", self.username, usage_cap)

    def set_last_model(self, model_id: str) -> None:
        """Set this person's next new-chat model from the admin console."""
        self.last_model_id = model_id
        get_db().collection(USERS).document(self.id).update({"last_model_id": model_id})
        logger.info("Default model for %s set to %s", self.username, model_id)

    def set_profile(self, profile: str) -> None:
        """
        Replace this user's "About you", cut to MAX_PROFILE_CHARS.

        Only the user writes it. The model may suggest an addition in a reply, and
        never saves one: a field that changes every conversation's prompt is the
        user's to word (research/0074, R6).
        """
        self.profile = profile.strip()[:MAX_PROFILE_CHARS]
        get_db().collection(USERS).document(self.id).update({"profile": self.profile})

    def set_password_hash(self, password_hash: str) -> None:
        self.password_hash = password_hash
        get_db().collection(USERS).document(self.id).update({"password": password_hash})

    def remember_settings(
        self, temperature: float, system_prompt: str, model_id: str, effort: str
    ) -> None:
        """Remember the other settings on send. Only the picker remembers the model.

        `effort` is the user's choice on `model_id`, "" for Default, so the next chat
        on that model opens at the same level.
        """
        self.last_temperature = temperature
        self.last_system_prompt = system_prompt
        self.last_efforts = {**self.last_efforts, model_id: effort}
        get_db().collection(USERS).document(self.id).update(
            {
                "last_temperature": temperature,
                "last_system_prompt": system_prompt,
                # The whole map, not a field path: model ids hold dots and slashes.
                "last_efforts": self.last_efforts,
            }
        )

    def record_usage(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        cost: float,
        conversation_id: str,
        model_id: str,
        *,
        cached_prompt_tokens: int = 0,
        cache_write_tokens: int = 0,
        plan_cost: float = 0.0,
    ) -> None:
        """
        Add one request's usage to this user's running totals and the log.

        Firestore Increment is used so concurrent requests from the same user
        can't lose an update by each writing a stale read-modify-write total.

        The two cache counts are subsets of `prompt_tokens` and go on the log
        row only. They are what shows whether the prompt cache is working: its
        discount is the biggest cost lever in the app, and until they were
        logged nothing could tell a cache that had stopped hitting from one that
        never did (research/0046).

        `plan_cost` is the part of `cost` that Lachlan's ChatGPT plan paid in
        place of the API key (research/0072). It goes on the log row only: the
        user's total and cap count `cost`, which is the API's price either way,
        and `cost - plan_cost` is what OpenAI actually billed.
        """
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        self.estimated_cost += cost

        db = get_db()
        db.collection(USERS).document(self.id).update(
            {
                "prompt_tokens": firestore.Increment(prompt_tokens),
                "completion_tokens": firestore.Increment(completion_tokens),
                "estimated_cost": firestore.Increment(cost),
            }
        )

        # The per-request log is what makes spend answerable after the fact -
        # which model, which conversation, which day. The previous version
        # defined this table but never wrote to it.
        log_ref = db.collection(USAGE_LOG).document()
        log_ref.set(
            {
                "id": log_ref.id,
                "user_id": self.id,
                "conversation_id": conversation_id,
                "model_id": model_id,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cached_prompt_tokens": cached_prompt_tokens,
                "cache_write_tokens": cache_write_tokens,
                "cost": cost,
                "plan_cost": plan_cost,
                "timestamp": datetime.now(UTC),
            }
        )
