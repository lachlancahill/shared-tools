"""
What a turn records for the reader and never sends the model (research/0075).

Timings, failed steps and sources live on the same segments that are replayed to
the model (0074), where an extra key would change the history's bytes and miss the
prompt cache on every later turn.
"""

from unittest.mock import MagicMock, patch

import pytest

from chat_kit.data.conversations import to_context
from chat_kit.llm.base import TextDelta, ThinkingDelta, ToolCall, Usage
from chat_kit.tools import ToolContext, run_tool, tools_for
from chat_kit.tools.sources import record_opened
from tests.kit.test_live_turn import _FakeModel, assistant_writes, run_turn

OFFERED = frozenset(spec.name for spec in tools_for(True))


def context() -> ToolContext:
    return ToolContext(user_id="u1", username="lachlan", conversation_id="conv-1")


def test_display_keys_never_reach_the_model():
    plain = [
        {"type": "thinking", "text": "Hmm."},
        {
            "type": "tool",
            "name": "web_search",
            "arguments": {"query": "kea"},
            "characters": 8,
            "preview": "a result",
        },
        {"type": "text", "text": "Found it."},
    ]
    shown = [
        {**plain[0], "seconds": 4.2},
        {
            **plain[1],
            "seconds": 1.8,
            "failed": True,
            "sources": [{"url": "https://example.org", "title": "Kea", "kind": "search"}],
        },
        plain[2],
    ]

    def sent(segments):
        message = {"role": "assistant", "content": "Found it.", "segments": segments}
        return to_context(message, "m1", OFFERED)

    assert sent(shown) == sent(plain)


@pytest.mark.parametrize(
    ("result", "read"),
    [
        ({"result": "x", "status": 200, "url": "https://a.org/final"}, True),
        # Refused, or answered with an error page.
        ({"result": "x", "status": 403, "url": ""}, False),
        # No server answered, from a service that says where it read.
        ({"result": "x", "status": None, "url": ""}, False),
        # Rendered, but the status was lost on the way: opened, status unknown.
        ({"result": "x", "status": None, "url": "https://a.org/"}, True),
        # A service too old to say: never accused of not having been read.
        ({"result": "x"}, True),
    ],
)
def test_a_page_counts_as_opened_only_if_it_was_read(result, read):
    ctx = context()

    assert record_opened(ctx, "https://a.org/", result) is read
    assert bool(ctx.sources) is read


def test_both_ends_of_a_redirect_are_recorded():
    ctx = context()
    record_opened(ctx, "http://a.org", {"result": "x", "status": 200, "url": "https://b.org/x"})

    assert [source["url"] for source in ctx.sources] == ["http://a.org", "https://b.org/x"]


def test_a_search_records_what_it_showed(monkeypatch):
    monkeypatch.setattr("chat_kit.constants.BRAVE_API_KEY", "k")
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "web": {"results": [{"title": "Kea", "url": "https://k.org", "description": "A parrot."}]}
    }
    ctx = context()
    with patch("chat_kit.tools.search.httpx.get", return_value=response):
        result = run_tool(ToolCall(id="1", name="web_search", arguments={"query": "kea"}), ctx)

    assert not result.failed
    assert ctx.sources == [{"url": "https://k.org", "title": "Kea", "kind": "search"}]


def test_a_tool_says_it_failed_and_the_words_do_not_decide():
    ctx = context()
    with patch("chat_kit.tools.fetch.call", return_value={"error": "no"}):
        refused = run_tool(
            ToolCall(id="1", name="fetch_url", arguments={"url": "https://a.org"}), ctx
        )
    page = {"result": "Error: a page about errors", "status": 200, "url": "https://b.org"}
    with patch("chat_kit.tools.fetch.call", return_value=page):
        read = run_tool(ToolCall(id="2", name="fetch_url", arguments={"url": "https://b.org"}), ctx)

    assert refused.failed
    assert not read.failed


def test_a_deferred_tools_failure_shows_through_its_envelope():
    ctx = context()
    call = ToolCall(
        id="1", name="use_skill_tool", arguments={"name": "no_such_tool", "arguments": {}}
    )

    assert run_tool(call, ctx).failed


def test_each_step_of_a_turn_is_timed_and_stored_with_what_it_ran_on(app):
    events = MagicMock()
    call = ToolCall(id="call-1", name="web_search", arguments={"query": "kea"})
    usage = Usage(prompt_tokens=1, completion_tokens=1)
    body, *_ = run_turn(
        app,
        [[ThinkingDelta("Hmm."), call, usage], [TextDelta("Found it."), usage]],
        [],
        events,
    )

    stored = assistant_writes(events)[0].kwargs
    thinking, tool, text = stored["segments"]
    assert thinking["seconds"] >= 0 and tool["seconds"] >= 0
    # Present even when empty: the record of what was shown is complete.
    assert tool["sources"] == []
    assert "seconds" not in text
    assert stored["model_id"] == _FakeModel.id
    assert body.index("event: thinking_done") < body.index("event: tool\n")
    assert '"answer_cost"' in body.split("event: done")[1]
