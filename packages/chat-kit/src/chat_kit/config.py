"""
What one app tells the kit about itself (research/0007, D8).

Everything that differs by *deployment* (project, database, buckets, secrets) is an
environment variable read by `constants`. Everything that differs by *app* is here:
the words on its page, what it tells the model about itself, and which models it
offers. Behaviour limits are the kit's own constants and the same for every app.

`create_app` calls `configure` once, before any route runs; the modules that need the
config read it through `current()`, so an unconfigured import fails loudly rather than
quietly using another app's words.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class AppConfig:
    # The app's name, in the page title and at the top of the sidebar.
    name: str
    # The one line above the composer on a new chat.
    hello: str
    # What this app is for and what its own tools are about: a layer of the system prompt
    # after the kit's preamble (`prompt.py`). Empty for a general assistant.
    about: str
    # What a new conversation's own half of the prompt starts as; the user can edit it.
    default_system_prompt: str
    # The models offered, by catalogue id, in menu order. Each must be one of
    # `llm.models.ALL_MODELS`; those whose provider has no key are left out.
    model_ids: tuple[str, ...]
    default_model_id: str
    # The cheap model that names new chats (`naming.py`).
    title_model_id: str


_current: AppConfig | None = None


def configure(config: AppConfig) -> None:
    """Install the app's config. Called by `create_app`, and by tests."""
    global _current
    _current = config
    # The model registry is derived from it, so it is rebuilt here rather than
    # read off the config on every call.
    from chat_kit.llm import models

    models.use(config)


def current() -> AppConfig:
    """The installed config. Raises if `configure` has not run: no app, no defaults."""
    if _current is None:
        raise RuntimeError("chat_kit is not configured: call chat_kit.create_app(config) first.")
    return _current
