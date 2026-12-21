"""
Which model the picker opens on.

The page names the model the composer starts on, and one that is not on the menu
leaves it with none. That is why a stored model ID is resolved through `get_model` rather than used
raw: IDs are retired from the registry whenever a provider replaces a checkpoint
(research/0030 retired the undated DeepSeek V4 Pro), and the user whose last
model was the retired one must land on the default.
"""

import json
import re
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from tests.kit.conftest import TEST_CONFIG
from tests.kit.test_live_turn import make_conversation, make_user, signed_in_client

MODEL = "anthropic/claude-opus-5-6"

SETTINGS = re.compile(r'<script type="application/json" id="settings-data">(.*?)</script>', re.S)


def page_settings(client) -> dict:
    """What the chat page hands the composer to start from."""
    return json.loads(SETTINGS.search(client.get("/").get_data(as_text=True)).group(1))


@pytest.fixture
def selected_model():
    """The model the chat page pre-selects for a user with a given last model."""

    def render(client, last_model_id):
        with patch("flask_login.utils._get_user") as get_user:
            user = get_user.return_value
            user.id = "u1"
            user.is_authenticated = True
            user.is_active = True
            user.is_anonymous = False
            user.get_id.return_value = "u1"
            user.last_model_id = last_model_id
            user.last_temperature = None
            user.last_system_prompt = None
            user.last_efforts = {}
            user.username = "lachlan"
            user.is_admin = False
            user.usage_cap = 10.0
            user.estimated_cost = 0.0
            user.usage_percentage = 0.0
            with (
                patch("chat_kit.routes.chat.prompts.list_prompts", return_value=[]),
                patch("chat_kit.routes.chat.conversations.list_conversations", return_value=[]),
            ):
                return client.get("/api/bootstrap").json["settings"]["model_id"]

    return render


@pytest.mark.parametrize(
    "last_model_id",
    [
        # Retired 2026-08-22, when Pro-0813 replaced it.
        "deepinfra/deepseek-ai/DeepSeek-V4-Pro",
        # Retired 2026-08-22 in favour of Flash-0731.
        "deepinfra/deepseek-ai/DeepSeek-V4-Flash",
        # Retired 2026-09-11, when V4.1-Flash replaced it (research/0037).
        "deepinfra/deepseek-ai/DeepSeek-V4-Flash-0731",
        # Retired 2026-07-19.
        "anthropic/claude-haiku-4-5",
        # A user who has never picked one.
        None,
    ],
)
def test_a_retired_last_model_opens_on_the_default(client, selected_model, last_model_id):
    assert selected_model(client, last_model_id) == TEST_CONFIG.default_model_id


def test_a_model_still_registered_is_the_one_selected(client, selected_model):
    assert selected_model(client, "anthropic/claude-opus-5-6") == "anthropic/claude-opus-5-6"


@pytest.mark.parametrize(
    ("retired", "successor"),
    [
        ("anthropic/claude-opus-5", "anthropic/claude-opus-5-6"),
        ("anthropic/claude-opus-5-5", "anthropic/claude-opus-5-6"),
        ("anthropic/claude-sonnet-5", "anthropic/claude-sonnet-5-5"),
        (
            "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash",
            "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214",
        ),
        (
            "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214",
        ),
        (
            "together/deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "together/deepseek-ai/DeepSeek-V4.1-Flash-1214",
        ),
    ],
)
def test_a_retired_model_opens_on_its_successor(client, selected_model, retired, successor):
    """
    Not on the default: for a Claude user that would mean another provider and
    another model, without saying so (research/0048).
    """
    assert selected_model(client, retired) == successor


def test_the_page_says_what_each_model_can_do(client):
    """
    The composer warns when a picture is attached to a model that cannot see it,
    and names what choosing no effort sends: "Default" on its own is a lie on a
    model where unset means thinking is *off* (research/0021).
    """
    with patch("flask_login.utils._get_user") as get_user:
        user = get_user.return_value
        user.id = "u1"
        user.is_authenticated = True
        user.is_active = True
        user.is_anonymous = False
        user.get_id.return_value = "u1"
        user.last_model_id = None
        user.last_temperature = None
        user.last_system_prompt = None
        user.last_efforts = {}
        user.username = "lachlan"
        user.is_admin = False
        user.usage_cap = 10.0
        user.estimated_cost = 0.0
        user.usage_percentage = 0.0
        models = {model["id"]: model for model in page_settings(client)["models"]}

    assert models["anthropic/claude-sonnet-5-5"]["supports_images"] is True
    assert models["deepinfra/zai-org/GLM-5.3"]["supports_images"] is False
    assert models["deepinfra/zai-org/GLM-5.3"]["default_effort"] == "low"
    assert models["anthropic/claude-sonnet-5-5"]["default_effort"] == ""


@pytest.mark.parametrize(
    ("stored", "opened_on"),
    [
        # Retired 2026-10-27 (research/0058).
        ("openai/gpt-5.6-sol", "openai/gpt-6.1-sol"),
        ("openai/gpt-5.6-terra", "openai/gpt-6.1-terra"),
        ("anthropic/claude-opus-5", "anthropic/claude-opus-5-6"),
        # No successor, so the default.
        ("deepinfra/deepseek-ai/DeepSeek-V4-Pro", TEST_CONFIG.default_model_id),
    ],
)
def test_a_conversation_on_a_retired_model_opens_on_the_one_it_will_run_on(app, stored, opened_on):
    """
    The browser selects the conversation's model in the picker, and a retired id
    is no option there: nothing is selected, and the conversation fails to open
    ("Could not open that conversation"). So the GET sends the resolved id.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch(
            "chat_kit.routes.chat.conversations.get_conversation",
            return_value=replace(make_conversation(), model_id=stored),
        ),
        patch("chat_kit.routes.chat.conversations.get_messages", return_value=[]),
        patch("chat_kit.routes.chat.live.get", return_value=None),
    ):
        body = signed_in_client(app).get("/api/conversations/conv-1").get_json()

    assert body["model_id"] == opened_on


def test_picking_a_model_updates_the_person_and_the_shared_chat_together(app):
    user = make_user()
    chat = replace(make_conversation(), user_id="household", effort="old-model-only")
    db = MagicMock()
    db.collection.side_effect = lambda collection: MagicMock(
        document=lambda doc_id: (collection, doc_id)
    )
    with (
        patch("flask_login.utils._get_user", return_value=user),
        patch("chat_kit.data.conversations.get_conversation", return_value=chat),
        patch("chat_kit.data.conversations.get_db", return_value=db),
    ):
        response = signed_in_client(app).put(
            "/api/model",
            json={"model_id": MODEL, "conversation_id": chat.id},
            headers={"X-CSRF-Token": "token"},
        )

    assert response.json == {"model_id": MODEL}
    batch = db.batch.return_value
    writes = dict(call.args for call in batch.update.call_args_list)
    assert writes == {
        ("users", user.id): {"last_model_id": MODEL},
        ("conversations", chat.id): {"model_id": MODEL, "effort": ""},
    }
    batch.commit.assert_called_once()


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"model_id": "not-an-offered-model"}, 400),
        ({"model_id": MODEL, "conversation_id": "somebody-elses-chat"}, 404),
    ],
)
def test_a_refused_model_change_does_not_update_even_the_personal_default(app, payload, status):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.data.conversations.get_conversation", return_value=None),
        patch("chat_kit.data.conversations.get_db") as db,
    ):
        response = signed_in_client(app).put(
            "/api/model", json=payload, headers={"X-CSRF-Token": "token"}
        )
    assert response.status_code == status
    db.assert_not_called()
