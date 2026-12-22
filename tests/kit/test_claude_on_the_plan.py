"""Claude turns on Lachlan's plan first, and the API key second (shared-tools research/0024)."""

from unittest.mock import MagicMock, patch

import pytest
from claude_plan.plan import PlanUnavailable

from chat_kit.llm import ChatMessage, TextDelta, ToolCall, Usage, anthropic_client, get_model

EVENTS = [
    {
        "type": "message_start",
        "message": {
            "usage": {
                "input_tokens": 2,
                "cache_read_input_tokens": 1000,
                "cache_creation_input_tokens": 100,
            }
        },
    },
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hm"}},
    {
        "type": "content_block_start",
        "index": 1,
        "content_block": {"type": "tool_use", "id": "c1", "name": "web_search"},
    },
    {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "input_json_delta", "partial_json": '{"query": "tides"}'},
    },
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 50}},
    {"type": "message_stop"},
]


def _ask():
    model = get_model("anthropic/claude-opus-5-6")
    question = [ChatMessage(role="user", content="Hi")]
    return model, anthropic_client.stream_completion(model, "s", question, 0.0, "low")


def test_a_plan_answer_is_costed_at_the_apis_price_and_credited_to_the_plan(monkeypatch):
    monkeypatch.setattr(
        anthropic_client, "_plan", lambda: MagicMock(open=lambda request, turn: iter(EVENTS))
    )
    model, stream = _ask()
    events = list(stream)

    assert TextDelta("Hm") in events
    assert ToolCall(id="c1", name="web_search", arguments={"query": "tides"}) in events
    usage = events[-1]
    assert (usage.prompt_tokens, usage.cached_prompt_tokens, usage.cache_write_tokens) == (
        1102,
        1000,
        100,
    )
    assert usage.plan_cost == pytest.approx(model.cost(1102, 50, 1000, 100))


def test_a_call_the_plan_cannot_take_is_answered_on_the_key(monkeypatch):
    refused = MagicMock(open=MagicMock(side_effect=PlanUnavailable("usage limit")))
    monkeypatch.setattr(anthropic_client, "_plan", lambda: refused)
    on_key = [TextDelta("Hello"), Usage(prompt_tokens=1, completion_tokens=1)]
    with patch.object(anthropic_client, "_stream_on_key", return_value=iter(on_key)):
        _, stream = _ask()
        assert list(stream) == on_key
