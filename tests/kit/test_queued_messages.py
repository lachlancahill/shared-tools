"""
A message queued while a turn is still streaming.

The mechanism is a queue on the conversation document plus a poll inside the
running generator, and it has two properties that are easy to break and hard to
notice. Firestore orders messages by `created_at`, so the assistant message the
follow-up interrupted has to be written *before* the follow-up itself or a
reload shows the question asked before the answer it followed. And the cost of a
turn is now the sum of several persisted messages rather than one, so the spend
budget and the `done` frame both have to accumulate.

See research/0029.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from google.cloud import firestore

from chat_kit import constants
from chat_kit.data import conversations
from chat_kit.data.conversations import QUEUED, Conversation
from chat_kit.data.users import User
from chat_kit.llm.base import TextDelta, ToolCall, ToolResult, Usage

CONVERSATION_ID = "conv-1"
USER_ID = "u1"


# --- The store ---


def fake_db(document: dict | None):
    """A Firestore stand-in whose one document is `document`, or absent if None."""
    db = MagicMock()
    doc_ref = db.collection.return_value.document.return_value
    doc_ref.get.return_value.exists = document is not None
    doc_ref.get.return_value.to_dict.return_value = document
    return db, doc_ref


def test_take_queued_returns_messages_and_empties_the_queue():
    now = datetime.now(UTC)
    document = {
        QUEUED: [
            {"id": "a", "text": "first", "at": now},
            {"id": "b", "text": "second", "at": now},
        ]
    }
    db, doc_ref = fake_db(document)

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        taken = conversations.take_queued(CONVERSATION_ID, now - timedelta(seconds=10))

    assert taken == [{"id": "a", "text": "first"}, {"id": "b", "text": "second"}]
    removed = doc_ref.update.call_args.args[0][QUEUED]
    assert isinstance(removed, firestore.ArrayRemove)
    assert removed.values == document[QUEUED]


def test_take_queued_discards_what_a_dead_stream_left_behind():
    """
    A record older than the stream reading it belongs to a turn that died. Its
    words are already back in the user's composer, so delivering them here would
    say them twice - but they are still cleared, or the document accumulates
    them forever.
    """
    stream_started = datetime.now(UTC)
    db, doc_ref = fake_db(
        {
            QUEUED: [
                {"text": "stale", "at": stream_started - timedelta(minutes=5)},
                {"text": "fresh", "at": stream_started + timedelta(seconds=1)},
            ]
        }
    )

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        taken = conversations.take_queued(CONVERSATION_ID, stream_started)

    assert [entry["text"] for entry in taken] == ["fresh"]
    removed = doc_ref.update.call_args.args[0][QUEUED]
    assert [entry["text"] for entry in removed.values] == ["stale", "fresh"]


def test_an_empty_queue_costs_a_read_and_nothing_else():
    """
    This runs at every tool-loop boundary and almost always finds nothing. A
    write on the empty path would double the cost of the commonest case.
    """
    db, doc_ref = fake_db({QUEUED: []})

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        assert conversations.take_queued(CONVERSATION_ID, datetime.now(UTC)) == []

    doc_ref.update.assert_not_called()


def test_a_full_queue_refuses_the_message():
    full = [{"text": "x", "at": datetime.now(UTC)}] * constants.MAX_QUEUED_MESSAGES
    db, doc_ref = fake_db({QUEUED: full})

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        assert conversations.queue_message(CONVERSATION_ID, "one more") is None

    doc_ref.update.assert_not_called()


def test_queueing_appends_rather_than_replaces():
    """
    ArrayUnion, so two tabs queueing at the same moment cannot lose one of the
    messages by writing the array they each read.
    """
    db, doc_ref = fake_db({QUEUED: []})

    with patch("chat_kit.data.conversations.get_db", return_value=db):
        entry_id = conversations.queue_message(CONVERSATION_ID, "follow-up")

    written = doc_ref.update.call_args.args[0][QUEUED]
    assert written.values[0]["text"] == "follow-up"
    # The id handed back is the one the stored message will carry.
    assert written.values[0]["id"] == entry_id


# --- The endpoint ---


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


def post_queue(app, body: dict):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return client.post(
        f"/api/chat/{CONVERSATION_ID}/queue",
        json=body,
        headers={"X-CSRF-Token": "token"},
    )


def test_queueing_into_someone_elses_conversation_is_a_404(app):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.stream.conversations.get_conversation", return_value=None),
        patch("chat_kit.routes.stream.conversations.queue_message") as queue_message,
    ):
        response = post_queue(app, {"message": "hello"})

    assert response.status_code == 404
    assert not queue_message.called


def test_a_full_queue_is_a_429(app):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch(
            "chat_kit.routes.stream.conversations.get_conversation",
            return_value=make_conversation(),
        ),
        patch("chat_kit.routes.stream.conversations.queue_message", return_value=None),
    ):
        response = post_queue(app, {"message": "hello"})

    assert response.status_code == 429


def test_the_endpoint_records_the_text_and_writes_no_message(app):
    """
    The generator writes the message, after it has closed the one the follow-up
    interrupted. Writing it here would time-stamp it before that answer.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch(
            "chat_kit.routes.stream.conversations.get_conversation",
            return_value=make_conversation(),
        ),
        patch(
            "chat_kit.routes.stream.conversations.queue_message", return_value="q1"
        ) as queue_message,
        patch("chat_kit.routes.stream.conversations.add_message") as add_message,
    ):
        response = post_queue(app, {"message": "  and also this  "})

    assert response.status_code == 200
    assert response.get_json()["id"] == "q1"
    queue_message.assert_called_once_with(CONVERSATION_ID, "and also this")
    assert not add_message.called


# --- The split, end to end through the route ---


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


@pytest.fixture
def streaming_app(app):
    """
    The chat route with everything outside the generator's own logic mocked.

    Yields a helper that runs one request and returns (sse_body, add_message
    spy). `passes` is the list of event lists `stream_completion` returns, one
    per model call; `queued` is what each queue poll finds, in order.
    """

    def run(passes: list[list], queued: list[list[str]]):
        polls = iter(
            [[{"id": f"q-{text}", "text": text} for text in texts] for texts in queued] + [[]] * 10
        )

        with (
            patch("flask_login.utils._get_user", return_value=make_user()),
            patch("chat_kit.routes.stream.get_model", return_value=_FakeModel),
            patch(
                "chat_kit.routes.stream.conversations.get_conversation",
                return_value=make_conversation(),
            ),
            patch("chat_kit.routes.stream.conversations.update_conversation_settings"),
            patch("chat_kit.routes.stream.conversations.get_context_messages", return_value=[]),
            patch("chat_kit.routes.stream.conversations.add_message") as add_message,
            patch(
                "chat_kit.routes.stream.conversations.take_queued",
                side_effect=lambda *_: next(polls),
            ) as take_queued,
            patch("chat_kit.turn.stream_completion", side_effect=passes),
            patch(
                "chat_kit.turn.run_tool",
                return_value=ToolResult(call_id="call-1", name="web_search", content="results"),
            ),
            patch.object(User, "remember_settings"),
            patch.object(User, "record_usage"),
            patch.object(User, "get_by_id", return_value=make_user()),
            patch("chat_kit.routes.stream.live.start"),
            patch("chat_kit.routes.stream.live.checkpoint", return_value=True),
            patch("chat_kit.routes.stream.live.finish"),
            # Polling is throttled to spare a round trip per iteration; the tests
            # exercise the boundary itself, not the throttle.
            patch.object(constants, "QUEUE_POLL_INTERVAL_SECONDS", 0.0),
        ):
            client = app.test_client()
            with client.session_transaction() as session:
                session["_csrf_token"] = "token"
            response = client.post(
                "/api/chat",
                json={"conversation_id": CONVERSATION_ID, "message": "first question"},
                headers={"X-CSRF-Token": "token"},
            )
            body = response.get_data(as_text=True)

        return body, add_message, take_queued

    return run


def _tool_pass():
    return [
        TextDelta("Looking."),
        ToolCall(id="call-1", name="web_search", arguments={"query": "q"}),
        Usage(prompt_tokens=100, completion_tokens=10),
    ]


def _answer_pass(text: str = "Here you go."):
    return [TextDelta(text), Usage(prompt_tokens=200, completion_tokens=20)]


def test_a_follow_up_joins_the_turn_at_the_tool_boundary(streaming_app):
    body, add_message, _ = streaming_app(
        passes=[_tool_pass(), _answer_pass()],
        queued=[["and also this"]],
    )

    assert "event: queued" in body
    assert "and also this" in body

    # The order these were written in is the order they will be read back in.
    written = [(call.args[1], call.args[2]) for call in add_message.call_args_list]
    assert written == [
        ("user", "first question"),
        ("assistant", "Looking."),
        ("user", "and also this"),
        ("assistant", "Here you go."),
    ]
    # Stored with the id the queue gave it, which is how a browser that lost the
    # stream recognises it as delivered (research/0044).
    follow_up = add_message.call_args_list[2]
    assert follow_up.kwargs["queue_id"] == "q-and also this"
    assert '"id": "q-and also this"' in body


def test_the_split_message_keeps_only_its_own_segments(streaming_app):
    """
    The tool call belongs to the message that made it. Carrying the segments
    across the split would replay it under the follow-up's answer as well.
    """
    _, add_message, _ = streaming_app(
        passes=[_tool_pass(), _answer_pass()],
        queued=[["and also this"]],
    )

    first, second = [c for c in add_message.call_args_list if c.args[1] == "assistant"]
    assert [s["type"] for s in first.kwargs["segments"]] == ["text", "tool"]
    assert [s["type"] for s in second.kwargs["segments"]] == ["text"]


def test_the_done_frame_bills_every_message_in_the_turn(streaming_app):
    """
    A split turn writes several assistant messages. Reporting only the last
    one's cost would under-report the turn by however much research it did
    before the follow-up arrived.
    """
    body, add_message, _ = streaming_app(
        passes=[_tool_pass(), _answer_pass()],
        queued=[["and also this"]],
    )

    billed = sum(c.kwargs["cost"] for c in add_message.call_args_list if c.args[1] == "assistant")
    reported = float(body.split('"cost": ')[1].split(",")[0])
    assert reported == pytest.approx(billed, rel=1e-6)
    assert billed > 0


def test_a_follow_up_typed_during_the_answer_still_continues_the_turn(streaming_app):
    """
    The model used no tools, so there is no boundary to catch it at. The check
    made when the model stops talking is what keeps it from being stranded.
    """
    body, add_message, _ = streaming_app(
        passes=[_answer_pass("First answer."), _answer_pass("Second answer.")],
        queued=[["one more thing"]],
    )

    assert "event: queued" in body
    written = [(call.args[1], call.args[2]) for call in add_message.call_args_list]
    assert written == [
        ("user", "first question"),
        ("assistant", "First answer."),
        ("user", "one more thing"),
        ("assistant", "Second answer."),
    ]


def test_an_empty_queue_ends_the_turn_as_before(streaming_app):
    body, add_message, take_queued = streaming_app(passes=[_answer_pass()], queued=[])

    assert "event: queued" not in body
    assert "event: done" in body
    assert take_queued.called
    written = [(call.args[1], call.args[2]) for call in add_message.call_args_list]
    assert written == [("user", "first question"), ("assistant", "Here you go.")]
