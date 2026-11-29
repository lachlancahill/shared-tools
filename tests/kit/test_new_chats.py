"""New chats are discoverable before the first answer, and naming cannot own them."""

from dataclasses import replace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from chat_kit import config, constants
from chat_kit.data import conversations, projects
from chat_kit.data.users import User
from chat_kit.llm import get_model
from chat_kit.llm.base import Usage


@pytest.fixture
def stored_chat(client, monkeypatch):
    """Exercise real store/route code; replace only the Firestore I/O boundary."""
    row = {}
    db = MagicMock()
    document = db.collection.return_value.document.return_value

    def snapshot(**kwargs):
        value = dict(row)
        result = MagicMock(exists=bool(value))
        result.to_dict.return_value = value
        result.get.side_effect = value.__getitem__
        return result

    document.get.side_effect = snapshot
    document.set.side_effect = row.update
    document.update.side_effect = row.update
    db.transaction.return_value.update.side_effect = lambda ref, fields: row.update(fields)
    monkeypatch.setattr(conversations, "get_db", lambda: db)
    # Run the real transaction body; Firestore's retry/commit protocol is its own.
    monkeypatch.setattr(conversations.firestore, "transactional", lambda function: function)
    user = User({"id": "u1", "username": "sam", "password": "x", "usage_cap": 0.0})
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "token"
    with (
        patch("flask_login.utils._get_user", return_value=user),
        patch.object(User, "remember_settings"),
        patch.object(User, "get_by_id", return_value=user),
        patch.object(User, "record_usage") as billed,
    ):
        conversation = conversations.create_conversation(
            "u1",
            "Opening question",
            "",
            0.0,
            get_model("").id,
            title_prompt="Opening question",
        )
        yield client, row, conversation, billed


def test_household_chat_keeps_the_author_and_only_opens_shared_rows(stored_chat, monkeypatch):
    _, row, private, _ = stored_chat
    household = replace(config.current(), shared_chats=True, iap_allows=lambda _: True)
    monkeypatch.setattr(config, "current", lambda: household)
    assert conversations.get_conversation(private.id, "member-b") is None
    shared = conversations.create_conversation("member-a", "Household", "", 1.0, get_model("").id)
    assert conversations.get_conversation(shared.id, "member-b").name == "Household"
    assert row["created_by"] == "member-a"


def test_naming_is_claimed_once_and_billed_independently(stored_chat):
    client, row, conversation, billed = stored_chat
    model = get_model("")
    usage = Usage(prompt_tokens=20, completion_tokens=4, provider_cost=0.002)
    with patch(
        "chat_kit.routes.chat.generate_title", return_value=("Useful title", model, usage)
    ) as generate:
        first = client.post(f"/api/conversations/{conversation.id}/title")
        second = client.post(f"/api/conversations/{conversation.id}/title")

    assert first.json == second.json == {"name": "Useful title"}
    assert row["title_state"] == "done"
    generate.assert_called_once_with("Opening question")
    billed.assert_called_once()
    assert billed.call_args.args[2] == 0.002
    # Naming must not move an idle chat to the top of message-based paging.
    assert row["updated_at"] == conversation.updated_at


def test_a_manual_rename_wins_while_naming_is_in_flight(stored_chat):
    client, row, conversation, billed = stored_chat

    def generate(prompt):
        conversations.update_conversation_settings(conversation, name="My chosen name")
        return "Generated name", get_model(""), Usage(20, 4, provider_cost=0.002)

    with patch("chat_kit.routes.chat.generate_title", side_effect=generate):
        response = client.post(f"/api/conversations/{conversation.id}/title")

    assert row["name"] == "My chosen name"
    assert response.json == {"name": "My chosen name"}
    billed.assert_called_once()


def test_deleting_during_naming_does_not_resurrect_the_chat(stored_chat):
    client, row, conversation, billed = stored_chat

    def generate(prompt):
        row.clear()
        return "Generated name", get_model(""), Usage(20, 4, provider_cost=0.002)

    with patch("chat_kit.routes.chat.generate_title", side_effect=generate):
        response = client.post(f"/api/conversations/{conversation.id}/title")

    assert response.status_code == 404
    assert row == {}
    billed.assert_called_once()


def test_a_failed_title_keeps_the_saved_opening_words(stored_chat):
    client, row, conversation, billed = stored_chat
    with patch("chat_kit.routes.chat.generate_title", side_effect=RuntimeError("provider down")):
        response = client.post(f"/api/conversations/{conversation.id}/title")

    assert response.json == {"name": "Opening question"}
    assert row["title_state"] == "done"
    billed.assert_not_called()


def test_naming_cannot_be_repeated_on_a_legacy_or_already_running_chat(stored_chat):
    client, row, conversation, _ = stored_chat
    with patch("chat_kit.routes.chat.generate_title") as generate:
        for state in (None, "generating", "done"):
            row.pop("title_state", None)
            if state:
                row["title_state"] = state
            assert client.post(f"/api/conversations/{conversation.id}/title").status_code == 200
    generate.assert_not_called()


def test_naming_checks_ownership_and_csrf(stored_chat):
    client, row, conversation, _ = stored_chat
    with patch("chat_kit.routes.chat.generate_title") as generate:
        row["user_id"] = "somebody-else"
        assert client.post(f"/api/conversations/{conversation.id}/title").status_code == 404
        row["user_id"] = "u1"
        client.environ_base["HTTP_X_CSRF_TOKEN"] = "invalid"
        assert client.post(f"/api/conversations/{conversation.id}/title").status_code == 400
    generate.assert_not_called()
    assert row["title_state"] == "pending"


def test_naming_does_not_spend_past_the_users_cap(stored_chat):
    client, row, conversation, billed = stored_chat
    with (
        patch.object(User, "is_over_cap", new_callable=PropertyMock, return_value=True),
        patch("chat_kit.routes.chat.generate_title") as generate,
    ):
        response = client.post(f"/api/conversations/{conversation.id}/title")

    assert response.json == {"name": "Opening question"}
    assert row["title_state"] == "done"
    generate.assert_not_called()
    billed.assert_not_called()


@pytest.mark.parametrize(
    ("message", "files", "project_id", "name"),
    [
        ("Research this question", [], None, "Research this question"),
        ("", [{"name": "notes.txt", "data": "data:text/plain;base64,aGk="}], None, "notes.txt"),
        ("Project research", [], "p1", "Project research"),
    ],
)
def test_a_new_chat_has_its_name_and_project_before_any_model_work(
    stored_chat, monkeypatch, message, files, project_id, name
):
    client, row, _, _ = stored_chat
    monkeypatch.setattr(constants, "PROJECTS_AVAILABLE", True)
    monkeypatch.setattr(constants, "SANDBOX_BASE_URL", "http://sandbox.test")
    project = projects.Project(id="p1", user_id="u1", name="Project")
    # These are unrelated persistence boundaries: the conversation store itself
    # stays real, including create/get and its immutable project binding.
    with (
        patch.object(projects, "get_project", return_value=project),
        patch.object(projects, "context_for", return_value={"name": "Project"}),
        patch.object(projects, "touch"),
        patch("chat_kit.routes.stream.live.busy_in_project", return_value=False),
        patch("chat_kit.routes.stream.live.start", return_value="version"),
        patch("chat_kit.routes.stream.live.finish"),
        patch.object(conversations, "get_context_messages", return_value=[]),
        patch.object(conversations, "add_message"),
        patch.object(conversations, "add_skill"),
        patch("chat_kit.turn.stream_completion") as model,
    ):
        response = client.post(
            "/api/chat",
            json={"message": message, "files": files, "project_id": project_id},
            buffered=False,
        )
        try:
            # The first frame is available while generation has not even started.
            assert b"event: meta" in next(iter(response.response))
            saved = conversations.get_conversation(row["id"], "u1")
            assert saved.name == name
            assert saved.project_id == project_id
            assert saved.title_state == "pending"
            assert row["title_prompt"] == name
            assert replace(saved, project_id="p1").workspace_id == "project-p1"
            model.assert_not_called()
        finally:
            response.close()
