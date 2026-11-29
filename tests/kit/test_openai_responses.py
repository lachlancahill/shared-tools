"""
OpenAI's models over the Responses API, and the reasoning both frontier
providers need handed back between tool calls (research/0057).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from chat_kit.llm import (
    ChatMessage,
    ImageContent,
    ReasoningItems,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolResult,
    Usage,
    anthropic_client,
    get_model,
    openai_responses_client,
)

SOL = get_model("openai/gpt-6.1-sol")
REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"}
THINKING = {"type": "thinking", "thinking": "summary", "signature": "signed"}


def _asked(reasoning: dict) -> list[ChatMessage]:
    """A tool loop one call in: the question, the call with its reasoning, the result."""
    return [
        ChatMessage(role="user", content="weather?"),
        ChatMessage(
            role="assistant",
            content="Checking.",
            tool_calls=(ToolCall(id="call_1", name="get_weather", arguments={"city": "Oslo"}),),
            reasoning_items=(reasoning,),
        ),
        ChatMessage(
            role="tool",
            content="",
            tool_results=(ToolResult(call_id="call_1", name="get_weather", content="Cold."),),
        ),
    ]


# --- What is sent ---


def test_carried_reasoning_goes_back_in_front_of_its_calls():
    """
    The order the model produced them in. Left out, the model redoes its
    reasoning without its own earlier working (research/0057).
    """
    items = openai_responses_client._to_input_items(_asked(REASONING))

    assert [i.get("type") or i["role"] for i in items] == [
        "user",
        "reasoning",
        "assistant",
        "function_call",
        "function_call_output",
    ]
    assert items[1] == REASONING
    assert items[3] == {
        "type": "function_call",
        "call_id": "call_1",
        "name": "get_weather",
        "arguments": '{"city": "Oslo"}',
    }
    assert items[4] == {"type": "function_call_output", "call_id": "call_1", "output": "Cold."}


def test_anthropic_resends_signed_thinking_ahead_of_its_tool_use():
    payload = anthropic_client._to_api_messages(_asked(THINKING))

    assert [b["type"] for b in payload[1]["content"]] == ["thinking", "text", "tool_use"]
    assert payload[1]["content"][0] == THINKING


def test_a_picture_goes_inside_the_tool_result():
    """Unlike chat completions, a function's output may carry an image itself."""
    picture = ImageContent(media_type="image/png", data=b"png")
    turn = [
        ChatMessage(
            role="tool",
            content="",
            tool_results=(
                ToolResult(call_id="c", name="generate_image", content="Made.", images=(picture,)),
            ),
        )
    ]

    (item,) = openai_responses_client._to_input_items(turn)

    assert item["output"][0] == {"type": "input_text", "text": "Made."}
    assert item["output"][1]["image_url"].startswith("data:image/png;base64,")


def test_the_request_keeps_nothing_at_openai_and_asks_for_the_reasoning():
    tool = SimpleNamespace(name="t", description="d", parameters={"type": "object"})
    with patch.object(openai_responses_client, "_client") as factory:
        list(openai_responses_client.stream_completion(SOL, "system", [], 0.0, "", (tool,)))
        kwargs = factory.return_value.responses.create.call_args.kwargs

    assert kwargs["instructions"] == "system"
    assert kwargs["store"] is False
    assert kwargs["include"] == ["reasoning.encrypted_content"]
    assert kwargs["tools"][0]["strict"] is False
    # The whole GPT-5 line rejects a temperature.
    assert "temperature" not in kwargs


# --- What comes back ---


def _event(type_, **fields):
    return SimpleNamespace(type=type_, **fields)


def _usage(input_tokens=100, output_tokens=40, cached=60):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached, cache_write_tokens=0),
    )


def _reasoning_done():
    part = MagicMock(**{"model_dump.return_value": {"type": "summary_text", "text": "s"}})
    item = SimpleNamespace(type="reasoning", id="rs_1", summary=[part], encrypted_content="e")
    return _event("response.output_item.done", item=item)


def _call_done():
    item = SimpleNamespace(
        type="function_call", call_id="call_1", name="get_weather", arguments='{"city":"Oslo"}'
    )
    return _event("response.output_item.done", item=item)


def _stream(events):
    with patch.object(openai_responses_client, "_client") as factory:
        factory.return_value.responses.create.return_value = iter(events)
        return list(openai_responses_client.stream_completion(SOL, "s", [], 0.0))


def test_a_tool_call_comes_with_the_reasoning_to_carry_and_the_usage_last():
    events = _stream(
        [
            _event("response.reasoning_summary_part.added"),
            _event("response.reasoning_summary_text.delta", delta="**Plan**"),
            _event("response.reasoning_summary_part.added"),
            _event("response.reasoning_summary_text.delta", delta="**Then**"),
            _reasoning_done(),
            _event("response.output_text.delta", delta="Checking."),
            _call_done(),
            _event("response.completed", response=SimpleNamespace(usage=_usage())),
        ]
    )

    # The summary's parts are kept apart; the first has nothing before it.
    assert events[:3] == [
        ThinkingDelta("**Plan**"),
        ThinkingDelta("\n\n"),
        ThinkingDelta("**Then**"),
    ]
    assert events[3] == TextDelta("Checking.")
    assert events[4] == ReasoningItems(
        (
            {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "s"}],
                "encrypted_content": "e",
            },
        )
    )
    assert events[5] == ToolCall(id="call_1", name="get_weather", arguments={"city": "Oslo"})
    assert events[6] == Usage(prompt_tokens=100, completion_tokens=40, cached_prompt_tokens=60)


def test_a_final_answer_carries_no_reasoning():
    """Reasoning is resent with tool calls; an answer is not resent at all."""
    events = _stream(
        [
            _reasoning_done(),
            _event("response.output_text.delta", delta="Done."),
            _event("response.completed", response=SimpleNamespace(usage=_usage())),
        ]
    )

    assert not any(isinstance(e, ReasoningItems) for e in events)


def test_a_response_cut_off_at_the_ceiling_is_still_billed():
    incomplete = SimpleNamespace(usage=_usage(output_tokens=64_000), incomplete_details="max")
    events = _stream([_event("response.incomplete", response=incomplete)])

    assert events[-1].completion_tokens == 64_000


def test_anthropic_yields_its_signed_thinking_with_the_calls():
    final = SimpleNamespace(
        content=[
            MagicMock(type="thinking", **{"model_dump.return_value": THINKING}),
            SimpleNamespace(type="tool_use", id="t1", name="get_weather", input={"city": "Oslo"}),
        ],
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
    )
    stream = MagicMock()
    stream.__enter__.return_value = stream
    stream.__iter__.return_value = iter([])
    stream.get_final_message.return_value = final

    with patch.object(anthropic_client, "_client") as factory:
        factory.return_value.messages.stream.return_value = stream
        events = list(
            anthropic_client.stream_completion(
                get_model("anthropic/claude-sonnet-5-5"), "s", [], 0.0
            )
        )

    assert events[0] == ReasoningItems((THINKING,))
    assert events[1] == ToolCall(id="t1", name="get_weather", arguments={"city": "Oslo"})


# --- The tool loop carries it ---


def test_the_tool_loop_keeps_the_reasoning_on_the_turn_it_resends(app):
    from tests.kit.test_live_turn import run_turn

    passes = [
        [
            ReasoningItems((REASONING,)),
            ToolCall(id="call-1", name="web_search", arguments={"query": "q"}),
            Usage(prompt_tokens=10, completion_tokens=5),
        ],
        [TextDelta("Answer."), Usage(prompt_tokens=20, completion_tokens=5)],
    ]
    _, model, _, _ = run_turn(app, passes, [], MagicMock())

    history = model.call_args_list[1].args[2]
    (asked,) = [m for m in history if m.tool_calls]
    assert asked.reasoning_items == (REASONING,)


# --- Who pays (research/0072) ---


def test_a_call_the_plan_takes_is_credited_to_the_plan_at_the_api_price():
    completed = SimpleNamespace(usage=_usage())
    events = [_event("response.completed", response=completed)]
    with (
        patch.object(openai_responses_client, "_client"),
        patch.object(openai_responses_client.plan, "open_responses") as opener,
    ):
        opener.return_value = (iter(events), True)
        usage = list(openai_responses_client.stream_completion(SOL, "s", [], 0.0))[-1]

    assert usage.plan_cost == SOL.cost(100, 40, 60, 0) > 0


def test_a_call_the_key_takes_credits_the_plan_nothing():
    completed = SimpleNamespace(usage=_usage())
    assert _stream([_event("response.completed", response=completed)])[-1].plan_cost == 0.0


def test_a_model_that_takes_a_temperature_never_asks_the_plan():
    """The plan refuses `temperature`, and a refusal would rest it for every other call."""
    from dataclasses import replace

    warm = replace(SOL, supports_temperature=True)
    with (
        patch.object(openai_responses_client, "_client") as factory,
        patch.object(openai_responses_client.plan, "open_responses") as opener,
    ):
        factory.return_value.responses.create.return_value = iter([])
        list(openai_responses_client.stream_completion(warm, "s", [], 0.3))

    opener.assert_not_called()
    assert factory.return_value.responses.create.call_args.kwargs["temperature"] == 0.3


def test_the_plans_share_survives_the_tool_loops_banking():
    from chat_kit.llm import Usage
    from chat_kit.turn import _add_usage

    first = Usage(prompt_tokens=1, completion_tokens=1, plan_cost=0.02)
    second = Usage(prompt_tokens=1, completion_tokens=1)  # this call fell back to the key
    assert _add_usage(first, second).plan_cost == 0.02
