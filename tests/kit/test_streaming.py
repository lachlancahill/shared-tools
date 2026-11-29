"""
The SSE streaming path.

The behaviour worth pinning is that a mid-stream disconnect still persists the
partial answer *and* the tokens it consumed - that is what makes cancellation
correct rather than a flag in a dictionary, and it is the thing a future
refactor is most likely to quietly break.
"""

from unittest.mock import patch

import pytest

from chat_kit.llm.base import TextDelta, ThinkingDelta, Usage
from chat_kit.turn import _append_delta, _persist, _segment_text, sse


def test_sse_frames_are_well_formed():
    frame = sse("delta", {"text": "hello"})

    assert frame.startswith("event: delta\n")
    assert 'data: {"text": "hello"}' in frame
    # A blank line terminates the frame; without it the client never dispatches.
    assert frame.endswith("\n\n")


def test_sse_escapes_newlines_in_payloads():
    """
    Newlines inside the payload must not terminate the frame early.

    JSON encoding handles this, but a well-meaning switch to raw text would
    break streaming of any multi-line code block.
    """
    frame = sse("delta", {"text": "line one\n\nline two"})

    assert frame.count("\n\n") == 1


class _FakeModel:
    id = "test/model"

    @staticmethod
    def cost(prompt_tokens, completion_tokens, cached_prompt_tokens=0, cache_write_tokens=0):
        full = prompt_tokens - cached_prompt_tokens - cache_write_tokens
        return (
            full + cached_prompt_tokens * 0.1 + cache_write_tokens * 1.25
        ) * 1e-6 + completion_tokens * 1e-5


@pytest.fixture
def persistence_spies():
    with (
        patch("chat_kit.routes.stream.conversations.add_message") as add_message,
        patch("chat_kit.routes.stream.User.get_by_id") as get_user,
    ):
        yield add_message, get_user


def test_persist_saves_partial_answer_and_bills_tokens(persistence_spies):
    """A disconnect mid-generation still saves the text and charges for it."""
    add_message, get_user = persistence_spies

    cost = _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[{"type": "text", "text": "Partial "}, {"type": "text", "text": "answer"}],
        usage=Usage(prompt_tokens=1000, completion_tokens=50),
    )

    add_message.assert_called_once()
    kwargs = add_message.call_args.kwargs
    assert add_message.call_args.args[2] == "Partial \n\nanswer"
    assert kwargs["prompt_tokens"] == 1000
    assert kwargs["completion_tokens"] == 50
    assert cost == pytest.approx(1000e-6 + 50e-5)

    get_user.return_value.record_usage.assert_called_once()


def test_persist_skips_writing_when_nothing_was_generated(persistence_spies):
    """An immediate failure should not leave an empty assistant message behind."""
    add_message, _ = persistence_spies

    cost = _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[],
        usage=Usage(prompt_tokens=0, completion_tokens=0),
    )

    add_message.assert_not_called()
    assert cost == 0.0


def test_persist_records_thinking_separately(persistence_spies):
    """
    Reasoning is stored flat as well as in place.

    In place is what the UI renders; the flat field is what every message stored
    before reasoning had a position renders from, and it has to keep being
    written or reopening a new conversation on an old client shows none.
    """
    add_message, _ = persistence_spies

    _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[
            {"type": "thinking", "text": "Reasoning "},
            {"type": "thinking", "text": "here"},
            {"type": "text", "text": "Answer"},
        ],
        usage=Usage(prompt_tokens=10, completion_tokens=5),
    )

    assert add_message.call_args.kwargs["thinking"] == "Reasoning \n\nhere"
    assert add_message.call_args.args[2] == "Answer"


def test_consecutive_deltas_join_into_one_text_segment():
    """
    Streaming arrives a few characters at a time, so without merging, a single
    paragraph would become hundreds of segments and hundreds of DOM nodes.
    """
    segments: list[dict] = []
    _append_delta(segments, "text", "Hello ")
    _append_delta(segments, "text", "world")

    assert segments == [{"type": "text", "text": "Hello world"}]


def test_a_tool_call_starts_a_new_text_segment():
    """
    The whole point of segments: text after a tool call is a *separate* block,
    so the UI can render it below that call instead of merging it into the
    paragraph above. Losing this makes the answer collapse back into one lump.
    """
    segments: list[dict] = []
    _append_delta(segments, "text", "Let me search.")
    segments.append({"type": "tool", "name": "web_search", "arguments": {"query": "q"}})
    _append_delta(segments, "text", "Here is what I found.")

    assert [s["type"] for s in segments] == ["text", "tool", "text"]
    assert segments[-1]["text"] == "Here is what I found."


def test_reasoning_keeps_its_place_among_the_text_and_the_tools():
    """
    Reasoning is positioned, not pooled.

    A model that thinks, searches, then thinks again about what it found used to
    have both thoughts merged into one block above the whole turn, which showed
    the second one before the search it was reacting to. Each run of reasoning is
    its own segment, and the deltas of one run still merge.
    """
    segments: list[dict] = []
    _append_delta(segments, "thinking", "I should ")
    _append_delta(segments, "thinking", "search.")
    segments.append({"type": "tool", "name": "web_search", "arguments": {"query": "q"}})
    _append_delta(segments, "thinking", "That answers it.")
    _append_delta(segments, "text", "Here is what I found.")

    assert [s["type"] for s in segments] == ["thinking", "tool", "thinking", "text"]
    assert segments[0]["text"] == "I should search."


def test_text_and_reasoning_do_not_merge_into_each_other():
    """
    They arrive on the same stream and merge by matching type, so a run of one
    must close the open segment of the other - otherwise reasoning would be
    appended to the answer and shown as part of it.
    """
    segments: list[dict] = []
    _append_delta(segments, "text", "Answering. ")
    _append_delta(segments, "thinking", "Wait.")
    _append_delta(segments, "text", "Corrected.")

    assert [s["type"] for s in segments] == ["text", "thinking", "text"]


def test_answer_text_is_the_prose_without_the_tools_or_the_reasoning():
    """What gets stored as `content` and resent as context is the prose only."""
    segments = [
        {"type": "thinking", "text": "Thinking about it."},
        {"type": "text", "text": "First. "},
        {"type": "tool", "name": "web_search", "arguments": {}, "preview": "results"},
        {"type": "text", "text": "Second."},
    ]

    assert _segment_text(segments, "text") == "First. \n\nSecond."
    assert _segment_text(segments, "thinking") == "Thinking about it."


def test_persist_stores_segments_for_replay(persistence_spies):
    """
    The interleaving has to survive a reload, or it only ever exists in the tab
    that watched it stream.
    """
    add_message, _ = persistence_spies
    segments = [
        {"type": "text", "text": "Searching now."},
        {
            "type": "tool",
            "name": "web_search",
            "arguments": {"query": "dog attack"},
            "characters": 4000,
            "preview": "results",
        },
    ]

    _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=segments,
        usage=Usage(prompt_tokens=10, completion_tokens=5),
    )

    assert add_message.call_args.kwargs["segments"] == segments


def test_persist_saves_a_turn_cancelled_before_it_said_anything(persistence_spies):
    """
    A turn stopped mid-search has no prose, but the search was still run and
    still paid for - so it must not be discarded as "nothing was generated".
    """
    add_message, _ = persistence_spies

    _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[{"type": "tool", "name": "web_search", "arguments": {"query": "q"}}],
        usage=Usage(prompt_tokens=1000, completion_tokens=0),
    )

    add_message.assert_called_once()


def test_stream_event_types_are_distinguishable():
    """The route branches on these types, so they must not collapse together."""
    assert isinstance(TextDelta("a"), TextDelta)
    assert not isinstance(ThinkingDelta("a"), TextDelta)
    assert not isinstance(Usage(1, 2), TextDelta)


def test_persist_estimates_completion_tokens_when_none_reported(persistence_spies):
    """
    A cancelled generation must not be recorded as free.

    Providers only report usage in a trailing chunk that an aborted stream never
    reaches, but the tokens were generated and billed to us regardless.
    """
    add_message, _ = persistence_spies

    cost = _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[{"type": "text", "text": "x" * 400}],
        usage=Usage(prompt_tokens=1000, completion_tokens=0),
    )

    billed = add_message.call_args.kwargs["completion_tokens"]
    assert billed == 100  # 400 characters / 4
    assert cost > _FakeModel.cost(1000, 0)


def test_a_message_too_large_to_store_is_still_billed(persistence_spies):
    """
    The store is the step that can fail - Firestore refuses a document over
    1 MiB - and the tokens were spent regardless. Billing after the store billed
    such a turn nothing.
    """
    add_message, get_user = persistence_spies
    add_message.side_effect = RuntimeError("document too large")

    with pytest.raises(RuntimeError):
        _persist(
            conversation_id="conv-1",
            user_id="user-1",
            model=_FakeModel,
            segments=[{"type": "text", "text": "A very long answer"}],
            usage=Usage(prompt_tokens=1000, completion_tokens=50),
        )

    get_user.return_value.record_usage.assert_called_once()


def test_the_cache_counts_reach_the_usage_log(persistence_spies):
    """They are how a prompt cache that stopped hitting shows up (research/0046)."""
    _, get_user = persistence_spies

    _persist(
        conversation_id="conv-1",
        user_id="user-1",
        model=_FakeModel,
        segments=[{"type": "text", "text": "Answer"}],
        usage=Usage(
            prompt_tokens=1000, completion_tokens=5, cached_prompt_tokens=900, cache_write_tokens=50
        ),
    )

    kwargs = get_user.return_value.record_usage.call_args.kwargs
    assert kwargs["cached_prompt_tokens"] == 900
    assert kwargs["cache_write_tokens"] == 50


def test_a_usage_limit_says_to_switch_model_and_anything_else_to_retry():
    """'Please try again' into a limit that lasts hours got three retries (0074)."""
    import httpx
    import openai

    from chat_kit.llm.models import get_model
    from chat_kit.turn import failure_message

    model = get_model("openai/gpt-6.2-astra")
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    plan_limit = openai.APIError(
        "The ChatGPT user has reached their Subscription Sharing usage limit",
        request=request,
        body=None,
    )
    rate_limit = openai.RateLimitError(
        "slow down", response=httpx.Response(429, request=request), body=None
    )

    for error in (plan_limit, rate_limit):
        assert failure_message(error, model) == (
            "GPT-6.2 Astra is unavailable for a while (usage limit). Try another model."
        )
    assert failure_message(RuntimeError("boom"), model) == (
        "The model failed to respond. Please try again."
    )


def test_text_either_side_of_a_tool_call_is_stored_a_paragraph_apart():
    """Glued, the narration ran into the answer: "...option.Updated the pack" (0074)."""
    segments: list[dict] = []
    _append_delta(segments, "text", "Now the note.")
    segments.append({"type": "tool", "name": "write_file", "arguments": {}, "preview": "ok"})
    _append_delta(segments, "text", "I've revised the opening.")
    segments.append({"type": "tool", "name": "list_files", "arguments": {}, "preview": "ok"})
    _append_delta(segments, "text", "\n")

    assert _segment_text(segments, "text") == "Now the note.\n\nI've revised the opening."
