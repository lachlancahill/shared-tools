"""Useful names at birth, refined independently of the chat's answer (0064)."""

from chat_kit.data.users import User
from chat_kit.llm import ModelSpec, Usage

TITLE_PROMPT_CHARS = 2000
INITIAL_NAME_CHARS = 80


def opening_words(message: str, filenames: list[str]) -> str:
    """Use typed words, or upload names, never extracted file bodies/base64."""
    return " ".join((message or ", ".join(filenames)).split())[:TITLE_PROMPT_CHARS]


def initial_name(words: str) -> str:
    """A readable saved name even if automatic naming never completes."""
    if len(words) <= INITIAL_NAME_CHARS:
        return words or "New Chat"
    return words[: INITIAL_NAME_CHARS - 1].rstrip() + "…"


def record_usage(user_id: str, conversation_id: str, model: ModelSpec, usage: Usage) -> None:
    """Bill naming separately: it is not an assistant message or answer cost."""
    cost = usage.provider_cost
    if cost is None:
        cost = model.cost(
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.cached_prompt_tokens,
            usage.cache_write_tokens,
        )
    if cost and (user := User.get_by_id(user_id)) is not None:
        user.record_usage(
            usage.prompt_tokens,
            usage.completion_tokens,
            cost,
            conversation_id,
            model.id,
            cached_prompt_tokens=usage.cached_prompt_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            plan_cost=usage.plan_cost,
        )
