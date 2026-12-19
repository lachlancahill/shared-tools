"""
Editing a sent message, and the search list beside it.

An edit replaces the message and everything after it, then runs the turn again
from there (research/0054). What has to hold: nothing is deleted until the turn
is certain to start, the history the model is sent stops at the edited message,
and the original's attachments come along with the new words.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from chat_kit import attachments, legal
from chat_kit.data import conversations
from chat_kit.data.conversations import Conversation
from chat_kit.data.users import User
from chat_kit.llm.base import TextDelta, Usage

CONVERSATION_ID = "conv-1"
USER_ID = "u1"
EDITED_AT = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)

# A stored user turn as attachments.render writes it: blocks, a blank line, words.
STORED = (
    '<file name="a.txt" note="text">\nalpha\n</file>\n'
    '<file name="b.png" note="image, attached">\n[picture]\n</file>\n\n'
    "what is in these?"
)


# --- Carrying the attachments over ---


def test_an_edit_keeps_the_attachments_and_takes_the_new_words():
    assert attachments.with_attachments_of(STORED, "and now?") == (
        '<file name="a.txt" note="text">\nalpha\n</file>\n'
        '<file name="b.png" note="image, attached">\n[picture]\n</file>\n\n'
        "and now?"
    )


def test_an_edit_of_a_plain_message_is_just_the_new_words():
    assert attachments.with_attachments_of("what is 2+2?", "what is 3+3?") == "what is 3+3?"


def test_the_carried_blocks_are_the_ones_render_wrote():
    rendered = attachments.render(
        "first words", [("notes.txt", b"some notes")], conversation_id=CONVERSATION_ID
    )
    edited = attachments.with_attachments_of(rendered.content, "second words")
    assert edited == rendered.content.replace("first words", "second words")


# --- The history stops at the edit ---


def _message_docs(rows):
    docs = []
    for row in rows:
        doc = MagicMock()
        doc.to_dict.return_value = row
        docs.append(doc)
    return docs


def test_history_stops_at_the_edited_message():
    rows = [
        # Migrated, with no time: sorts first, and is always before the edit.
        {"role": "user", "content": "old", "created_at": None},
        {"role": "assistant", "content": "older answer", "created_at": EDITED_AT - timedelta(1)},
        {"role": "user", "content": "edited", "created_at": EDITED_AT},
        {"role": "assistant", "content": "after", "created_at": EDITED_AT + timedelta(1)},
    ]
    db = MagicMock()
    messages = db.collection.return_value.document.return_value.collection.return_value
    messages.order_by.return_value.stream.return_value = _message_docs(rows)

    with patch.object(conversations, "get_db", return_value=db):
        history = conversations.get_context_messages(
            CONVERSATION_ID, include_images=False, before=EDITED_AT
        )

    assert [m.content for m in history] == ["old", "older answer"]


def test_a_long_tail_is_deleted_in_batches_firestore_accepts():
    db = MagicMock()
    query = db.collection.return_value.document.return_value.collection.return_value.where
    query.return_value.stream.return_value = [MagicMock() for _ in range(950)]
    for document in query.return_value.stream.return_value:
        document.to_dict.return_value = {}

    with patch.object(conversations, "get_db", return_value=db):
        deleted = conversations.delete_messages_from(CONVERSATION_ID, EDITED_AT)

    assert deleted == 950
    assert db.batch.return_value.commit.call_count == 3
    assert db.batch.return_value.delete.call_count == 950


# --- Through the route ---


def make_user() -> User:
    return User({"id": USER_ID, "username": "lachlan", "password": "x", "usage_cap": 0.0})


def make_conversation() -> Conversation:
    return Conversation(
        id=CONVERSATION_ID,
        user_id=USER_ID,
        name="Chat",
        system_prompt="",
        temperature=0.0,
        model_id="test/model",
    )


class _FakeModel:
    id = "test/model"
    display_name = "Test Model"
    max_output_tokens = 64_000
    context_tokens = 1_000_000
    supports_tools = True
    supports_images = False
    default_effort = ""
    supported_efforts = ()

    @staticmethod
    def cost(prompt_tokens, completion_tokens, cached_prompt_tokens=0, cache_write_tokens=0):
        return prompt_tokens * 1e-6 + completion_tokens * 1e-5


EDITED = {
    "id": "m-edit",
    "role": "user",
    "content": STORED,
    "images": [{"name": "img-1.png", "file_name": "b.png"}],
    "created_at": EDITED_AT,
}


@pytest.fixture
def edit(app):
    """
    Run one edit request and return (body, mocks). `live_turn` is what
    live.get reports, `message` is what get_message finds, and `fits` is
    whether the conversation fits the model.
    """

    def run(*, message=EDITED, live_turn=None, fits=True, body=None):
        with (
            patch("flask_login.utils._get_user", return_value=make_user()),
            patch("chat_kit.routes.stream.get_model", return_value=_FakeModel),
            patch(
                "chat_kit.routes.stream.conversations.get_conversation",
                return_value=make_conversation(),
            ),
            patch("chat_kit.routes.stream.conversations.get_message", return_value=message),
            patch("chat_kit.routes.stream.conversations.update_conversation_settings"),
            patch(
                "chat_kit.routes.stream.conversations.get_context_messages", return_value=[]
            ) as history,
            patch("chat_kit.routes.stream.conversations.delete_messages_from") as delete_from,
            patch("chat_kit.routes.stream.conversations.add_message") as add_message,
            patch("chat_kit.routes.stream.conversations.take_queued", return_value=[]),
            patch("chat_kit.routes.stream.fits_context", return_value=fits),
            patch(
                "chat_kit.turn.stream_completion",
                side_effect=[[TextDelta("Answer."), Usage(prompt_tokens=10, completion_tokens=2)]],
            ),
            patch.object(User, "remember_settings"),
            patch.object(User, "record_usage"),
            patch.object(User, "get_by_id", return_value=make_user()),
            patch("chat_kit.routes.stream.live.get", return_value=live_turn),
            patch("chat_kit.routes.stream.live.start"),
            patch("chat_kit.routes.stream.live.checkpoint", return_value=True),
            patch("chat_kit.routes.stream.live.finish"),
        ):
            client = app.test_client()
            with client.session_transaction() as session:
                session["_csrf_token"] = "token"
            response = client.post(
                "/api/chat",
                json=body
                or {
                    "conversation_id": CONVERSATION_ID,
                    "message": "and now?",
                    "edit_message_id": "m-edit",
                },
                headers={"X-CSRF-Token": "token"},
            )
            text = response.get_data(as_text=True)

        return text, {"history": history, "delete_from": delete_from, "add_message": add_message}

    return run


def test_an_edit_cuts_the_thread_and_resends_with_the_attachments(edit):
    body, mocks = edit()

    assert "event: done" in body
    mocks["delete_from"].assert_called_once_with(CONVERSATION_ID, EDITED_AT)
    assert mocks["history"].call_args.kwargs["before"] == EDITED_AT

    user_write = mocks["add_message"].call_args_list[0]
    assert user_write.args[1:] == ("user", attachments.with_attachments_of(STORED, "and now?"))
    assert user_write.kwargs["images"] == EDITED["images"]


def test_the_first_frame_names_the_message_it_writes(edit):
    """The bubble gets its Edit button from this, without a reload."""
    body, mocks = edit()

    message_id = mocks["add_message"].call_args_list[0].kwargs["message_id"]
    assert message_id
    assert f'"message_id": "{message_id}"' in body.split("\n\n")[0]


def test_legal_checks_cannot_inherit_reads_or_cases_from_the_replaced_tail(edit):
    db = MagicMock()
    messages = db.collection.return_value.document.return_value.collection.return_value
    messages.order_by.return_value.stream.return_value = _message_docs(
        [
            {
                "role": "assistant",
                "content": "Kept",
                "read_ids": ["before"],
                "created_at": EDITED_AT - timedelta(seconds=1),
            },
            {
                "role": "assistant",
                "content": "Removed",
                "read_ids": ["after"],
                "created_at": EDITED_AT + timedelta(seconds=1),
            },
        ]
    )
    conversation = replace(make_conversation(), tool_groups=("nz-law",), skills=("nz-law",))
    with (
        patch("tests.kit.test_edit_message.make_conversation", return_value=conversation),
        patch.object(conversations, "get_db", return_value=db),
        patch.object(
            legal, "check_messages", side_effect=lambda cid, rows: [None] * len(rows)
        ) as check,
    ):
        body, _ = edit()
    assert "event: done" in body
    history = check.call_args.args[1]
    assert [m["content"] for m in history] == ["Kept", "Answer."]
    assert "after" not in {uid for m in history for uid in m.get("read_ids", [])}


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"live_turn": {"part": 0}}, "Wait for this answer to finish"),
        ({"message": None}, "can no longer be edited"),
        ({"message": {**EDITED, "role": "assistant"}}, "can no longer be edited"),
        ({"message": {**EDITED, "created_at": None}}, "can no longer be edited"),
        (
            {
                "body": {
                    "conversation_id": CONVERSATION_ID,
                    "message": "and now?",
                    "edit_message_id": "m-edit",
                    "files": [{"name": "x.txt", "data": "data:text/plain;base64,eA=="}],
                }
            },
            "Files cannot be added",
        ),
        ({"fits": False}, "too long"),
    ],
)
def test_a_refused_edit_deletes_nothing(edit, overrides, error):
    body, mocks = edit(**overrides)

    assert "event: error" in body
    assert error in body
    assert not mocks["delete_from"].called
    assert not mocks["add_message"].called


# --- The search list ---


def test_the_names_endpoint_lists_every_chat(client):
    names = [{"id": "c1", "name": "Tax return", "project_id": None}]
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.list_names", return_value=names) as list_names,
    ):
        body = client.get("/api/conversations/names").get_json()

    list_names.assert_called_once_with(USER_ID)
    assert body == {"items": names}


def test_stored_messages_carry_their_id_for_edit(client):
    stored = [{"id": "m1", "role": "user", "content": "hi"}]
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch(
            "chat_kit.routes.chat.conversations.get_conversation",
            return_value=make_conversation(),
        ),
        patch("chat_kit.routes.chat.conversations.get_messages", return_value=stored),
        patch("chat_kit.routes.chat.live.get", return_value=None),
    ):
        body = client.get(f"/api/conversations/{CONVERSATION_ID}").get_json()

    assert body["messages"][0]["id"] == "m1"
