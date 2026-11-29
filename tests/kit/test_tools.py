"""
The tool layer: the registry, dispatch, and the fragment reassembly.

Three things here are worth pinning because each fails quietly rather than
loudly: the tool list's order (a prompt-cache invalidation, invisible except on
the bill), the OpenAI argument accumulation (a half-parsed tool call), and the
fact that the SSRF checks, which used to live here, now live in the sandbox
service's own suite (services/sandbox/test_fetch.py) where the fetching happens.
"""

import inspect
import json
from dataclasses import replace
from unittest.mock import Mock

from chat_kit.llm.base import ChatMessage, ToolCall, ToolResult
from chat_kit.llm.openai_client import _to_api_messages, _ToolCallAccumulator
from chat_kit.tools import TOOLS, TOOLS_BY_NAME, ToolContext, run_tool, tools_for

CONTEXT = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")

# --- The registry ---


def test_tool_list_is_fixed_and_ordered():
    """
    Tool definitions are serialised ahead of the system prompt, so a tool list
    that changes between turns changes the prompt prefix and throws away the
    conversation's prompt cache - the biggest cost lever in the app. Nothing
    surfaces that except a larger bill, so the list is pinned here.
    """
    # The sent list, not the dispatch registry, is the cached prefix. Adding a
    # deferred research tool must not change these bytes (research/0062).
    assert [t.name for t in tools_for(False)] == [
        "web_search",
        "fetch_url",
        "browse",
        "load_skill",
        "use_skill_tool",
    ]


def test_tool_schemas_are_valid_json_schema_objects():
    """Both providers reject a malformed schema at request time, on every call."""
    for tool in TOOLS:
        assert tool.description.strip()
        assert tool.parameters["type"] == "object"
        assert set(tool.parameters.get("required", [])) <= set(tool.parameters["properties"])


# --- Dispatch ---


def test_unknown_tool_returns_a_message_the_model_can_act_on():
    """Models invent tool names; that must not end the turn."""
    result = run_tool(ToolCall(id="call-1", name="do_magic", arguments={}), CONTEXT)

    assert result.call_id == "call-1"
    assert "no tool named" in result.content
    # The list of real names is included so the model can correct itself.
    assert "fetch_url" in result.content


def test_bad_arguments_come_back_as_an_error_not_an_exception():
    result = run_tool(ToolCall(id="call-1", name="fetch_url", arguments={"nonsense": 1}), CONTEXT)

    assert result.content.startswith("Error:")


def test_a_failing_tool_returns_an_error_rather_than_propagating(monkeypatch):
    """
    A tool failure is an ordinary outcome the model can respond to. Letting it
    propagate would abort a turn the user has already partly paid for.
    """
    spec = TOOLS_BY_NAME["web_search"]
    boom = Mock(side_effect=RuntimeError("network went away"))
    monkeypatch.setitem(TOOLS_BY_NAME, "web_search", replace(spec, run=boom))

    result = run_tool(ToolCall(id="call-1", name="web_search", arguments={"query": "x"}), CONTEXT)

    assert "network went away" in result.content


def test_a_type_error_inside_a_tool_is_a_failure_not_bad_arguments(monkeypatch, caplog):
    """
    Only the arguments the model sent are the model's mistake. A TypeError from a
    bug inside the tool used to come back as "bad arguments", at WARNING, with no
    traceback - so the one log line that could find the bug did not say where.
    """

    def buggy(query: str, context: ToolContext) -> str:
        return len(None)

    monkeypatch.setitem(
        TOOLS_BY_NAME, "web_search", replace(TOOLS_BY_NAME["web_search"], run=buggy)
    )

    result = run_tool(ToolCall(id="call-1", name="web_search", arguments={"query": "x"}), CONTEXT)

    assert "web_search failed: TypeError" in result.content
    assert any(record.exc_info for record in caplog.records if record.levelname == "ERROR")


def test_every_tool_accepts_the_turn_context():
    """Dispatch hands every tool `context`; one that does not take it could never run."""
    for spec in TOOLS_BY_NAME.values():
        assert "context" in inspect.signature(spec.run).parameters, spec.name


# --- OpenAI fragment reassembly ---


def _delta(index, *, id=None, name=None, arguments=None):
    """One streamed tool-call fragment, shaped like the SDK's."""
    function = Mock(name=None, arguments=arguments)
    function.name = name
    return Mock(index=index, id=id, function=function)


def test_arguments_split_across_chunks_are_reassembled():
    """
    The whole point of the accumulator: no prefix of a JSON object parses, so
    the fragments must be concatenated before json.loads sees them.
    """
    accumulator = _ToolCallAccumulator()
    accumulator.feed([_delta(0, id="call-1", name="fetch_url", arguments='{"ur')])
    accumulator.feed([_delta(0, arguments='l": "https://ex')])
    accumulator.feed([_delta(0, arguments='ample.com"}')])

    (call,) = accumulator.flush()

    assert call == ToolCall(id="call-1", name="fetch_url", arguments={"url": "https://example.com"})


def test_concurrent_tool_calls_are_kept_apart_by_index():
    """Fragments interleave; `index`, not arrival order, says which call is which."""
    accumulator = _ToolCallAccumulator()
    accumulator.feed([_delta(0, id="a", name="web_search", arguments='{"query": ')])
    accumulator.feed([_delta(1, id="b", name="fetch_url", arguments='{"url": "u"}')])
    accumulator.feed([_delta(0, arguments='"cats"}')])

    first, second = accumulator.flush()

    assert first.arguments == {"query": "cats"}
    assert second.arguments == {"url": "u"}


def test_a_tool_call_with_no_arguments_parses_as_empty():
    """A zero-parameter tool sends no argument fragments at all."""
    accumulator = _ToolCallAccumulator()
    accumulator.feed([_delta(0, id="a", name="ping", arguments="")])

    (call,) = accumulator.flush()

    assert call.arguments == {}


def test_truncated_arguments_do_not_raise():
    """A cut-off stream must not take the request down with it."""
    accumulator = _ToolCallAccumulator()
    accumulator.feed([_delta(0, id="a", name="fetch_url", arguments='{"url": "htt')])

    (call,) = accumulator.flush()

    assert call.arguments == {}


# --- Message rendering ---


def test_openai_renders_tool_calls_and_results_in_matching_pairs():
    """A tool result whose call_id matches no call is rejected by the provider."""
    payload = _to_api_messages(
        "sys",
        [
            ChatMessage(role="user", content="hi"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="c1", name="fetch_url", arguments={"url": "u"}),),
            ),
            ChatMessage(
                role="tool",
                content="",
                tool_results=(ToolResult(call_id="c1", name="fetch_url", content="text"),),
            ),
        ],
    )

    assistant = payload[2]
    tool = payload[3]
    assert assistant["tool_calls"][0]["id"] == "c1"
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"url": "u"}
    assert tool == {"role": "tool", "tool_call_id": "c1", "content": "text"}


def test_anthropic_returns_tool_results_as_user_messages():
    """Anthropic has no `tool` role - results ride inside a user turn."""
    from chat_kit.llm.anthropic_client import _to_api_messages as to_anthropic

    payload = to_anthropic(
        [
            ChatMessage(
                role="assistant",
                content="Looking that up.",
                tool_calls=(ToolCall(id="c1", name="fetch_url", arguments={"url": "u"}),),
            ),
            ChatMessage(
                role="tool",
                content="",
                tool_results=(ToolResult(call_id="c1", name="fetch_url", content="text"),),
            ),
        ]
    )

    assert [block["type"] for block in payload[0]["content"]] == ["text", "tool_use"]
    assert payload[1]["role"] == "user"
    assert payload[1]["content"][0]["tool_use_id"] == "c1"


# The SSRF checks and PDF detection that used to live in this file now live in
# services/sandbox/test_fetch.py, beside the fetch implementation they guard.
