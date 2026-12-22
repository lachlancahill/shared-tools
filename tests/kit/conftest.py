"""
Shared test fixtures for the chat kit (research/0007).

Secrets are set before chat_kit.constants is imported, because that module
fails loudly at import time when a required variable is missing - which is the
behaviour we want in production and have to accommodate here.

These tests came from the chat app with the code (2026-11-29). They run against
`TEST_CONFIG`, an app that offers every model the kit knows, so a model's menu is
tested once here rather than in each app.
"""

import os

# Every secret is set here, including the optional provider keys. constants.py
# falls back to Secret Manager for anything missing when not on Cloud Run, so a
# gap would make the test suite hit the network.
for _name, _value in {
    "FLASK_SECRET_KEY": "test-secret-key",
    "ACCOUNT_CREATION_SECRET": "test-invite-code",
    "ANTHROPIC_API_KEY": "test-anthropic-key",
    "CLAUDE_PLAN_TOKEN": "test-claude-plan-token",
    "OPENAI_API_KEY": "test-openai-key",
    "DEEPINFRA_API_KEY": "test-deepinfra-key",
    "TOGETHER_API_KEY": "test-together-key",
    "BRAVE_API_KEY": "test-brave-key",
    "GOOGLE_CLOUD_PROJECT": "test-project",
    # TEST_CONFIG offers nz-law, which needs a service; the tests fake its client.
    "NZ_LAW_URL": "http://nz-law.test",
}.items():
    os.environ.setdefault(_name, _value)

import pytest  # noqa: E402

from chat_kit import config  # noqa: E402
from chat_kit.llm.models import ALL_MODELS  # noqa: E402

TEST_CONFIG = config.AppConfig(
    name="Chat",
    hello="What are you working on?",
    about="",
    default_system_prompt=(
        "You are a knowledgeable, direct assistant. Give the most useful answer you can, "
        "at whatever length the question actually needs."
    ),
    model_ids=tuple(m.id for m in ALL_MODELS),
    default_model_id="deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214",
    title_model_id="openai/gpt-5.6-luna",
    # Every family, including the two groups that are off by default, so each is tested.
    tools=config.TOOL_FAMILIES,
)
# Installed at import, as `create_app` would: modules read it at call time.
config.configure(TEST_CONFIG)


@pytest.fixture
def app():
    """A Flask app with CSRF disabled, so tests exercise the routes not the guard."""
    from chat_kit.app import create_app

    application = create_app(TEST_CONFIG)
    application.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


class _NoPlanConnection:
    """A Firestore with no ChatGPT plan connection document in it."""

    def document(self, path):
        from types import SimpleNamespace

        return SimpleNamespace(get=lambda: SimpleNamespace(exists=False))


@pytest.fixture(autouse=True)
def nobody_signed_in_to_the_plan(monkeypatch):
    """
    Every OpenAI call asks Lachlan's ChatGPT plan first (research/0072). In tests
    nobody is signed in, so each call falls to the API-key client the test fakes,
    and no test reaches the real connection.
    """
    from chatgpt_plan.plan import Plan

    from chat_kit.llm import plan

    monkeypatch.setattr(plan, "connection", lambda: Plan(_NoPlanConnection(), "any/where"))


@pytest.fixture(autouse=True)
def no_claude_plan(monkeypatch):
    """Likewise for Claude calls and Lachlan's Claude plan (shared-tools research/0024)."""
    from functools import lru_cache
    from types import SimpleNamespace

    from claude_plan.plan import PlanUnavailable

    from chat_kit.llm import anthropic_client

    def refuse(request, turn):
        raise PlanUnavailable("no plan in tests")

    unsigned = SimpleNamespace(open=refuse, finish=lambda turn: None)
    monkeypatch.setattr(anthropic_client, "_plan", lru_cache(lambda: unsigned))
