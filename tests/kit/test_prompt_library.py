"""
The saved prompt library.

The behaviour worth pinning is the ownership path and the fact that a saved
prompt is *copied* into a conversation rather than referenced - the second is a
decision that looks like an oversight until it is written down (data/prompts.py).
"""

from unittest.mock import patch

import pytest

from chat_kit.constants import MAX_PROMPT_CHARS, MAX_PROMPT_NAME_CHARS, MAX_SAVED_PROMPTS
from chat_kit.data import prompts
from chat_kit.data.prompts import PromptLimitReached, SavedPrompt


def test_prompts_are_stored_under_their_owner():
    """
    Ownership is the path, not a field. A prompt in a subcollection of the user
    cannot be read by asking for someone else's - there is no query to forget to
    filter.
    """
    with patch("chat_kit.data.prompts.get_db") as get_db:
        collection = get_db.return_value.collection
        user_document = collection.return_value.document
        user_document.return_value.collection.return_value.stream.return_value = []

        prompts.list_prompts("user-1")

        collection.assert_called_once_with("users")
        collection.return_value.document.assert_called_once_with("user-1")


def test_saving_past_the_limit_fails_loudly():
    """
    A save that appears to work and does not is the worst outcome for something
    somebody just typed, so this raises rather than returning None.
    """
    full = [SavedPrompt(id=str(i), name=f"p{i}", text="") for i in range(MAX_SAVED_PROMPTS)]

    with (
        patch.object(prompts, "list_prompts", return_value=full),
        pytest.raises(PromptLimitReached),
    ):
        prompts.create_prompt("user-1", "one more", "text")


def test_a_name_and_body_are_capped_rather_than_rejected():
    """
    Both caps exist to bound what goes into a prompt and a dropdown, not to
    police the user - truncating keeps the save working.
    """
    with (
        patch.object(prompts, "list_prompts", return_value=[]),
        patch("chat_kit.data.prompts.get_db") as get_db,
    ):
        saved = prompts.create_prompt("user-1", "n" * 500, "t" * (MAX_PROMPT_CHARS + 100))

        user_document = get_db.return_value.collection.return_value.document.return_value
        prompt_document = user_document.collection.return_value.document.return_value
        written = prompt_document.set.call_args[0][0]

    assert len(written["name"]) == MAX_PROMPT_NAME_CHARS
    assert len(written["text"]) == MAX_PROMPT_CHARS
    assert saved.name == "n" * MAX_PROMPT_NAME_CHARS


def test_an_unnamed_prompt_still_gets_a_name():
    """A blank entry in the picker is unusable; "Untitled" at least selects."""
    with (
        patch.object(prompts, "list_prompts", return_value=[]),
        patch("chat_kit.data.prompts.get_db"),
    ):
        assert prompts.create_prompt("user-1", "   ", "text").name == "Untitled"


def test_the_chat_page_offers_the_builtin_default_separately(client, app):
    """
    The picker's "Default" position restores the built-in, which is not the same
    as what the textarea opens with once a user has written their own.
    """
    from tests.kit.conftest import TEST_CONFIG

    class _User:
        id = "u1"
        username = "lachlan"
        is_authenticated = True
        is_active = True
        is_anonymous = False
        last_model_id = None
        last_temperature = None
        last_system_prompt = "Only speak in haiku."
        last_efforts = {}
        is_admin = False
        usage_cap = 5.0
        estimated_cost = 1.0
        usage_percentage = 20

        def get_id(self):
            return "u1"

    with (
        patch("flask_login.utils._get_user", return_value=_User()),
        patch("chat_kit.routes.chat.prompts.list_prompts", return_value=[]),
        patch("chat_kit.routes.chat.conversations.list_conversations", return_value=[]),
    ):
        body = client.get("/").get_data(as_text=True)
        left_off = client.get("/api/bootstrap").json["settings"]["system_prompt"]

    assert left_off == "Only speak in haiku."
    assert TEST_CONFIG.default_system_prompt in body
