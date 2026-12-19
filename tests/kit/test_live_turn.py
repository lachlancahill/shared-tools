"""
The live turn: the answer so far, readable by a browser that was not on the
stream's connection, and the Stop that finally reaches the server.

Both exist because Cloud Run never tells the container a browser went away
(research/0044), so the turn always runs to the end. Three properties are easy
to break without anything looking wrong: a Stop has to end the turn *with* what
was said so far stored, it has to land before a tool that costs money rather
than after, and the live record has to disappear only once the answer is stored
- the other order lets a watching browser reload into a conversation that ends
on its own question, which is the bug this fixes.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, call, patch

import pytest
from google.api_core import exceptions as google_exceptions

from chat_kit import constants
from chat_kit.data import live
from chat_kit.data.conversations import Conversation
from chat_kit.data.users import User
from chat_kit.llm.base import TextDelta, ToolCall, ToolResult, Usage

CONVERSATION_ID = "conv-1"
USER_ID = "u1"


# --- The store ---


def fake_document(data: dict | None):
    """A Firestore stand-in whose live document is `data`, or absent if None."""
    db = MagicMock()
    document = db.collection.return_value.document.return_value
    document.get.return_value.exists = data is not None
    document.get.return_value.to_dict.return_value = data
    return db, document


VERSION = datetime(2026, 10, 28, 8, 2, 10, tzinfo=UTC)


def test_a_checkpoint_is_the_stop_check():
    """
    The update carries the record's version as a precondition, which a deleted
    record fails - and so does one another turn has started since, which is
    what kept a stopped turn running for eleven minutes (debug/2026-10-28).
    One round trip, both jobs.
    """
    db, document = fake_document({})
    document.update.side_effect = google_exceptions.FailedPrecondition("gone or replaced")
    with patch("chat_kit.data.live.get_db", return_value=db):
        said = [{"type": "text", "text": "Hi"}]
        assert live.checkpoint(CONVERSATION_ID, VERSION, 0, said) is None
    db.write_option.assert_called_with(last_update_time=VERSION)

    newer = VERSION + timedelta(seconds=2)
    document.update.side_effect = None
    document.update.return_value.update_time = newer
    with patch("chat_kit.data.live.get_db", return_value=db):
        assert live.checkpoint(CONVERSATION_ID, VERSION, 0, []) == newer


def test_a_turn_ends_only_its_own_record():
    """The other order is how one turn's ending stopped another."""
    db, document = fake_document({})
    document.delete.side_effect = google_exceptions.FailedPrecondition("replaced")
    with patch("chat_kit.data.live.get_db", return_value=db):
        live.finish(CONVERSATION_ID, VERSION)
    db.write_option.assert_called_with(last_update_time=VERSION)


def test_a_record_nobody_has_touched_for_too_long_is_not_live():
    """An instance that died mid-turn leaves its record behind; nothing else clears it."""
    stale = datetime.now(UTC) - timedelta(seconds=constants.LIVE_TURN_STALE_SECONDS + 1)
    db, _ = fake_document({"updated_at": stale, "part": 0, "segments": []})
    with patch("chat_kit.data.live.get_db", return_value=db):
        assert live.get(CONVERSATION_ID) is None


def test_a_fresh_record_is_the_answer_so_far():
    segments = [{"type": "text", "text": "Half an ans"}]
    db, _ = fake_document({"updated_at": datetime.now(UTC), "part": 1, "segments": segments})
    with patch("chat_kit.data.live.get_db", return_value=db):
        snapshot = live.get(CONVERSATION_ID)

    assert snapshot["part"] == 1
    assert snapshot["segments"] == segments


def test_stopping_a_turn_that_is_not_running_says_so():
    """So the browser knows to fall back to closing its own connection."""
    db, document = fake_document(None)
    with patch("chat_kit.data.live.get_db", return_value=db):
        assert live.stop(CONVERSATION_ID) is False
    assert not document.delete.called


# --- The endpoints ---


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


def signed_in_client(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return client


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", f"/api/chat/{CONVERSATION_ID}/stop"), ("get", f"/api/chat/{CONVERSATION_ID}/live")],
)
def test_someone_elses_turn_is_a_404(app, method, path):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.stream.conversations.get_conversation", return_value=None),
        patch("chat_kit.routes.stream.live.stop") as stop,
        patch("chat_kit.routes.stream.live.get") as get,
    ):
        response = getattr(signed_in_client(app), method)(path, headers={"X-CSRF-Token": "token"})

    assert response.status_code == 404
    assert not stop.called and not get.called


# --- The turn, end to end through the route ---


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


def run_turn(
    app,
    passes: list[list],
    checkpoints: list[bool],
    events: MagicMock,
    question_kept: bool = True,
):
    """
    Run one request with the generator's surroundings mocked.

    `checkpoints` is what each live checkpoint reports, in order - False is a
    Stop. `events` records the persist and live calls in the order they happen.
    `question_kept` False is the turn's question edited away before a stopped
    turn heard the Stop.
    """
    # A checkpoint returns the record's next version, or None once it is gone.
    answers = iter([VERSION if live_now else None for live_now in checkpoints + [True] * 50])

    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.stream.get_model", return_value=_FakeModel),
        patch(
            "chat_kit.routes.stream.conversations.get_conversation",
            return_value=make_conversation(),
        ),
        patch("chat_kit.routes.stream.conversations.update_conversation_settings"),
        patch("chat_kit.routes.stream.conversations.get_context_messages", return_value=[]),
        patch("chat_kit.routes.stream.conversations.take_queued", return_value=[]),
        patch("chat_kit.routes.stream.conversations.add_message", events.add_message),
        patch(
            "chat_kit.routes.stream.conversations.get_message",
            return_value={"id": "question"} if question_kept else None,
        ) as get_message,
        patch("chat_kit.routes.stream.live.start", events.start),
        patch("chat_kit.routes.stream.live.finish", events.finish),
        patch(
            "chat_kit.routes.stream.live.checkpoint",
            side_effect=lambda *_: next(answers),
        ) as checkpoint,
        patch("chat_kit.turn.stream_completion", side_effect=passes) as model,
        patch(
            "chat_kit.turn.run_tool",
            return_value=ToolResult(call_id="call-1", name="web_search", content="results"),
        ) as run_tool,
        patch.object(User, "remember_settings"),
        patch.object(User, "record_usage"),
        patch.object(User, "get_by_id", return_value=make_user()),
        # Every event is a checkpoint, so a test can put the Stop exactly where
        # it wants it; the throttle is not what is under test.
        patch.object(constants, "LIVE_CHECKPOINT_INTERVAL_SECONDS", 0.0),
    ):
        response = signed_in_client(app).post(
            "/api/chat",
            json={"conversation_id": CONVERSATION_ID, "message": "question"},
            headers={"X-CSRF-Token": "token"},
        )
        body = response.get_data(as_text=True)

    events.get_message = get_message
    return body, model, run_tool, checkpoint


def assistant_writes(events: MagicMock) -> list:
    return [c for c in events.add_message.call_args_list if c.args[1] == "assistant"]


def test_a_stop_mid_answer_keeps_what_was_said_and_ends_like_a_turn(app):
    """
    The stream ends with a `done` frame, not a dropped connection, so the browser
    treats it as finished - and what it shows is exactly what was stored.
    """
    events = MagicMock()
    passes = [[TextDelta("One. "), TextDelta("Two. "), TextDelta("Three.")]]
    body, _, _, _ = run_turn(app, passes, checkpoints=[True, False], events=events)

    (written,) = assistant_writes(events)
    assert written.args[2] == "One. Two. "
    assert "event: done" in body
    assert '"stopped": true' in body


def test_a_stop_lands_before_a_tool_that_costs_money(app):
    """A picture is thirty seconds and real money; stopping after it is too late."""
    events = MagicMock()
    passes = [
        [
            TextDelta("Drawing."),
            ToolCall(id="call-1", name="web_search", arguments={"query": "q"}),
            Usage(prompt_tokens=100, completion_tokens=10),
        ]
    ]
    # One checkpoint per event while the model talks, then the forced one before
    # the tool.
    body, model, run_tool, _ = run_turn(
        app, passes, checkpoints=[True, True, True, False], events=events
    )

    assert not run_tool.called
    assert model.call_count == 1
    (written,) = assistant_writes(events)
    # Stored without a result, which draws as interrupted - what it was.
    assert written.kwargs["segments"][-1] == {
        "type": "tool",
        "name": "web_search",
        "arguments": {"query": "q"},
    }
    assert '"stopped": true' in body


def test_the_live_record_goes_only_after_the_answer_is_stored(app):
    """
    A watching browser reloads the moment the record disappears. The other order
    reloads it into a conversation that ends on its own question.
    """
    events = MagicMock()
    run_turn(app, [[TextDelta("Done."), Usage(prompt_tokens=1, completion_tokens=1)]], [], events)

    names = [c[0] for c in events.mock_calls if c[0] in ("add_message", "start", "finish")]
    assert names == ["add_message", "start", "add_message", "finish"]
    assert events.mock_calls[-1] == call.finish(CONVERSATION_ID, VERSION)


def test_the_browser_learns_the_conversation_only_once_there_is_a_turn_to_stop(app):
    """
    `meta` is what a Stop is addressed by. Sent before the record existed, a Stop
    in the first moments found nothing and the turn ran to the end unseen.
    """
    events = MagicMock()
    events.start.side_effect = RuntimeError("Firestore unavailable")
    body, model, _, _ = run_turn(app, [[TextDelta("Hi.")]], [], events)

    # No record, so no address for a Stop and no turn: just the error.
    assert "event: meta" not in body
    assert "event: error" in body
    assert not model.called
    # And nothing to end, since nothing was started.
    assert not events.finish.called


def test_failed_checkpoint_does_not_discard_a_paid_answer(app):
    events = MagicMock()
    from chat_kit.turn import Turn

    original = Turn._still_live

    def failing_checkpoint(self, force=False):
        with patch(
            "chat_kit.turn.live.checkpoint",
            side_effect=google_exceptions.ServiceUnavailable("offline"),
        ):
            return original(self, force)

    with patch.object(Turn, "_still_live", failing_checkpoint):
        body, _, _, _ = run_turn(app, [[TextDelta("Paid answer.")]], [], events)
    assert assistant_writes(events)[0].args[2] == "Paid answer."
    assert "event: done" in body


def test_storage_failure_sends_error_and_does_not_bill_twice(app):
    events = MagicMock()

    def store(*args, **kwargs):
        if args[1] == "assistant":
            raise google_exceptions.ServiceUnavailable("message store offline")

    events.add_message.side_effect = store
    with patch("chat_kit.turn._bill") as bill:
        body, _, _, _ = run_turn(app, [[TextDelta("Keep this answer.")]], [], events)
    assert "event: error" in body and "could not be saved" in body
    assert "event: done" not in body
    assert bill.call_count == 1
    assert events.finish.called


def test_a_stopped_answer_sorts_before_anything_sent_after_the_stop(app):
    """
    The stop is heard at the model's next event, which can be minutes later, by
    which time the user may have asked again. The answer is dated to when the
    turn was last confirmed live, not to when it noticed.
    """
    events = MagicMock()
    events.start.return_value = VERSION
    run_turn(app, [[TextDelta("One. "), TextDelta("Two.")]], checkpoints=[False], events=events)

    (written,) = assistant_writes(events)
    stopped_at = written.kwargs["created_at"]
    assert stopped_at is not None and stopped_at <= datetime.now(UTC)


def test_a_stopped_answer_to_an_edited_question_is_billed_not_stored(app):
    """
    Stop, fix the question, send it again: the edit cuts the thread from the old
    question, and the old turn - still thinking when the edit landed - must not
    put its answer into the new thread when it finally hears the Stop.
    """
    events = MagicMock()
    with patch("chat_kit.turn._bill") as bill:
        run_turn(
            app,
            [[TextDelta("One. "), TextDelta("Two.")]],
            checkpoints=[False],
            events=events,
            question_kept=False,
        )

    assert assistant_writes(events) == []
    assert bill.called
    asked = events.get_message.call_args.args[1]
    assert asked == events.add_message.call_args_list[0].kwargs["message_id"]


def test_a_finished_answer_is_dated_when_it_is_stored(app):
    events = MagicMock()
    run_turn(app, [[TextDelta("Done."), Usage(prompt_tokens=1, completion_tokens=1)]], [], events)

    (written,) = assistant_writes(events)
    assert written.kwargs["created_at"] is None


def test_an_unstopped_turn_says_it_was_not_stopped(app):
    events = MagicMock()
    body, _, _, checkpoint = run_turn(
        app, [[TextDelta("Fine."), Usage(prompt_tokens=1, completion_tokens=1)]], [], events
    )

    assert '"stopped": false' in body
    # The snapshot carries the answer so far, for a browser that is not here.
    assert checkpoint.call_args.args[3][0]["text"].startswith("Fine")


def test_the_done_frame_names_the_stored_answer_for_the_word_button(app):
    """A streamed answer learns its id here; the Word button needs it (0074, R3)."""
    events = MagicMock()
    body, _, _, _ = run_turn(
        app, [[TextDelta("A draft."), Usage(prompt_tokens=1, completion_tokens=1)]], [], events
    )

    (written,) = assistant_writes(events)
    assert written.kwargs["message_id"]
    assert f'"answer_id": "{written.kwargs["message_id"]}"' in body
