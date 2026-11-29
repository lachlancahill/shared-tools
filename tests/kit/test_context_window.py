"""
The whole conversation is sent, and the model's window is what bounds it
(research/0046).
"""

import json
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from chat_kit import constants
from chat_kit.data import conversations
from chat_kit.llm import ChatMessage
from chat_kit.llm.models import ALL_MODELS
from chat_kit.turn import fits_context


def test_every_registered_model_has_the_catalogues_window():
    """
    Each window is llm-catalogue's: Anthropic's and DeepInfra's refreshed from
    their APIs, OpenAI's typed from a measurement (research/0048). A wrong-high
    value is a provider 400 mid-answer, a wrong-low one refuses conversations the
    model could read.
    """
    import llm_catalogue

    for model in ALL_MODELS:
        entry = llm_catalogue.get(model.id.replace("/", ":", 1))
        assert model.context_tokens == entry.context_tokens, model.id


@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.id)
def test_every_model_leaves_room_for_a_real_conversation(model):
    """A window smaller than the room one turn needs would refuse every message."""
    history = [ChatMessage(role="user", content="x" * 100_000)]
    assert fits_context(model, "system", history), model.id


def test_a_conversation_past_the_window_does_not_fit():
    model = replace(ALL_MODELS[0], context_tokens=262_144)
    per_token = constants.CHARS_PER_TOKEN_ESTIMATE
    room = model.max_output_tokens + constants.TOOL_OUTPUT_CHAR_BUDGET // per_token
    limit_chars = (model.context_tokens - room) * per_token

    assert fits_context(model, "", [ChatMessage(role="user", content="x" * limit_chars)])
    assert not fits_context(
        model, "", [ChatMessage(role="user", content="x" * (limit_chars + per_token))]
    )


def test_the_whole_conversation_is_read_not_a_window():
    """
    A window of the latest messages moved the start of the prompt every turn,
    so the provider's prefix cache missed on the whole conversation.
    """
    docs = [
        MagicMock(**{"to_dict.return_value": {"role": "user", "content": f"m{i}"}})
        for i in range(90)
    ]
    db = MagicMock()
    query = db.collection.return_value.document.return_value.collection.return_value.order_by
    query.return_value.stream.return_value = iter(docs)

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        history = conversations.get_context_messages("conv-1", include_images=False)

    assert [m.content for m in history] == [f"m{i}" for i in range(90)]
    assert not query.return_value.limit.called


def test_a_turn_too_long_for_the_model_is_refused_before_anything_is_written(app):
    from tests.kit.test_live_turn import (
        CONVERSATION_ID,
        _FakeModel,
        make_conversation,
        make_user,
        signed_in_client,
    )

    small = type("Small", (_FakeModel,), {"context_tokens": 200_000})
    long_history = [ChatMessage(role="user", content="x" * 900_000)]

    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.stream.get_model", return_value=small),
        patch(
            "chat_kit.routes.stream.conversations.get_conversation",
            return_value=make_conversation(),
        ),
        patch("chat_kit.routes.stream.conversations.update_conversation_settings"),
        patch(
            "chat_kit.routes.stream.conversations.get_context_messages",
            return_value=long_history,
        ),
        patch("chat_kit.routes.stream.conversations.add_message") as add_message,
        patch("chat_kit.turn.stream_completion") as model,
        patch("chat_kit.data.users.User.remember_settings"),
    ):
        body = (
            signed_in_client(app)
            .post(
                "/api/chat",
                json={"conversation_id": CONVERSATION_ID, "message": "question"},
                headers={"X-CSRF-Token": "token"},
            )
            .get_data(as_text=True)
        )

    assert "event: error" in body
    assert "too long for Test Model" in body
    add_message.assert_not_called()
    model.assert_not_called()


# --- The context meter: the same estimate, shown before it refuses ---


def test_a_loaded_conversation_says_how_full_it_is(app):
    """
    The meter starts from what the next turn would be sent: the system prompt and
    every stored message, counted as `fits_context` counts them.
    """
    from tests.kit.test_live_turn import make_conversation, make_user, signed_in_client

    messages = [
        {"id": "m1", "role": "user", "content": "q" * 600},
        {"id": "m2", "role": "assistant", "content": "a" * 900},
    ]
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch(
            "chat_kit.routes.chat.conversations.get_conversation", return_value=make_conversation()
        ),
        patch("chat_kit.routes.chat.conversations.get_messages", return_value=messages),
        patch("chat_kit.routes.chat.live.get", return_value=None),
        patch("chat_kit.routes.chat.build_system_prompt", return_value="s" * 300),
    ):
        body = signed_in_client(app).get("/api/conversations/conv-1").get_json()

    assert body["context_tokens"] == (300 + 600 + 900) // constants.CHARS_PER_TOKEN_ESTIMATE


def test_a_finished_turn_says_how_full_the_conversation_now_is(app):
    """
    `done` carries the size the next turn starts from: the question and the
    stored answer included, so the meter moves without reloading the thread.
    """
    from chat_kit.llm import TextDelta, Usage
    from tests.kit.test_live_turn import run_turn

    answer = "a" * 900
    with patch("chat_kit.routes.stream.build_system_prompt", return_value="s" * 300):
        body, _, _, _ = run_turn(
            app, [[TextDelta(answer), Usage(prompt_tokens=1, completion_tokens=1)]], [], MagicMock()
        )

    done = json.loads(body.split("event: done\ndata: ")[1].split("\n")[0])
    expected = (300 + len("question") + len(answer)) // constants.CHARS_PER_TOKEN_ESTIMATE
    assert done["context_tokens"] == expected
