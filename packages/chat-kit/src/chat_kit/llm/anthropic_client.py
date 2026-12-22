"""
Anthropic completions via the native SDK.

Using the native SDK rather than the OpenAI-compatible shim buys three things
that matter here: adaptive thinking, prompt caching (a real cost saving on long
conversations, which is the only line item that meaningfully affects the
budget), and exact token counts including cache hits.
"""

from __future__ import annotations

import json
import logging
import threading
from base64 import b64encode
from collections.abc import Iterator
from functools import lru_cache
from typing import TYPE_CHECKING

from chat_kit.constants import CLAUDE_PLAN_TOKEN, PROVIDER_API_KEYS
from chat_kit.lazy import load_anthropic
from chat_kit.llm.base import (
    ChatMessage,
    ImageContent,
    ReasoningItems,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolResult,
    Usage,
)
from chat_kit.llm.models import ModelSpec

if TYPE_CHECKING:
    import anthropic
    from claude_plan.plan import Plan

logger = logging.getLogger(__name__)

# The beta that `block_binding` in the thinking settings needs.
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"

# The ceiling now comes from the model (ModelSpec.max_output_tokens), because it
# is a per-model limit and a shared constant could only ever be the smallest
# one. Streaming means a long response risks no HTTP timeout, and the model stops
# when it is done rather than when it hits this.


@lru_cache(maxsize=1)
def _client() -> anthropic.Anthropic:
    # The SDK is imported here rather than at module top because it is the
    # largest subtree of the cold-start import - thousands of files read off a
    # fresh container image, the measured bulk of the ~20s boot (research/debug/
    # 2026-08-26-cold-start-23s.md). Nothing in this module needs it until the
    # first completion.
    anthropic = load_anthropic()
    return anthropic.Anthropic(api_key=PROVIDER_API_KEYS["anthropic"])


@lru_cache(maxsize=1)
def _plan() -> Plan:
    """This process's use of Lachlan's Claude plan, made on the first Claude call."""
    from claude_plan.plan import Plan

    return Plan(CLAUDE_PLAN_TOKEN)


def finish_turn() -> None:
    """
    Let go of the plan's process, if this turn ended with one waiting for tool results.

    A turn that ends in an answer has closed it already; one stopped or failed while its
    tools ran has not. Nothing to do in a process that has made no Claude call.

    The turn's name is its thread, because the kit runs a turn from start to end in one.
    """
    if _plan.cache_info().currsize:
        _plan().finish(threading.get_ident())


def _to_api_messages(messages: list[ChatMessage]) -> list[dict]:
    """
    Render our messages in Anthropic's shape.

    Anthropic has no `tool` role: results go back as `tool_result` blocks inside
    an ordinary *user* message. An assistant turn that called tools becomes a
    list of blocks - its signed thinking, its text if any, then one `tool_use`
    block per call: the order the model wrote them in.
    A user turn with images becomes a list too: one `image` block each, then
    the text. Every other turn stays a plain string, so the payload for a
    conversation without any of this is byte-for-byte what it was.
    """
    payload: list[dict] = []

    for message in messages:
        if message.tool_results:
            payload.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": result.call_id,
                            "content": _tool_result_content(result),
                        }
                        for result in message.tool_results
                    ],
                }
            )
            continue

        if message.tool_calls:
            blocks: list[dict] = list(message.reasoning_items)
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            blocks.extend(
                {
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": call.arguments,
                }
                for call in message.tool_calls
            )
            payload.append({"role": "assistant", "content": blocks})
            continue

        if message.images:
            # Images ahead of the text, which is the order Anthropic documents
            # as working best when the text refers to them - and it does: the
            # `<file>` note naming each picture is in the text.
            payload.append(
                {
                    "role": "user",
                    "content": [
                        *_image_blocks(message.images),
                        {"type": "text", "text": message.content},
                    ],
                }
            )
            continue

        payload.append({"role": message.role, "content": message.content})

    return payload


def _tool_result_content(result: ToolResult) -> str | list[dict]:
    """
    A result's content: the string, or blocks when it carries a picture.

    A `tool_result` block's content may itself be a list of text and image
    blocks, which is how a model that can see images is shown the picture
    generate_image made (research/0041). Text first, then the image, so the
    sentence naming the picture is read before it. A result without an image
    stays a plain string, as it always was.
    """
    if not result.images:
        return result.content
    return [{"type": "text", "text": result.content}, *_image_blocks(result.images)]


def _image_blocks(images: tuple[ImageContent, ...]) -> list[dict]:
    return [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": image.media_type,
                "data": b64encode(image.data).decode("ascii"),
            },
        }
        for image in images
    ]


def stream_completion(
    model: ModelSpec,
    system_prompt: str,
    messages: list[ChatMessage],
    temperature: float,
    effort: str = "",
    tools: tuple = (),
) -> Iterator[StreamEvent]:
    """
    Stream one Anthropic completion: on Lachlan's plan where it can be, else on the API key.

    Only a failure before the first words moves to the key (shared-tools research/0024).
    """
    if CLAUDE_PLAN_TOKEN:
        from claude_plan.plan import PlanUnavailable

        try:
            events = _plan().open(
                {
                    "model": model.api_model_name,
                    "system": system_prompt,
                    "messages": _to_api_messages(messages),
                    "tools": _to_api_tools(tools),
                    "max_tokens": model.max_output_tokens,
                    "effort": effort,
                },
                turn=threading.get_ident(),
            )
        except PlanUnavailable as reason:
            logger.info("Claude call to the API key: %s", reason)
        else:
            yield from _read_plan(model, events)
            return
    yield from _stream_on_key(model, system_prompt, messages, temperature, effort, tools)


def _to_api_tools(tools: tuple) -> list[dict]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
    ]


def _read_plan(model: ModelSpec, events: Iterator[dict]) -> Iterator[StreamEvent]:
    """
    One plan response as our events. The plan's are the API's own, as plain dicts.

    No ReasoningItems: the plan's process keeps its own signed thinking between tool
    calls, and thinking signed for the plan's account is no use to the key's.
    """
    calls: dict[int, dict] = {}
    prompt = read = write = output = 0

    def usage() -> Usage:
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=output,
            cached_prompt_tokens=read,
            cache_write_tokens=write,
            # Charged to the user at the API's price either way, as for OpenAI's plan.
            plan_cost=model.cost(prompt, output, read, write),
        )

    for event in events:
        if event["type"] == "message_start":
            counts = event["message"]["usage"]
            read = counts.get("cache_read_input_tokens") or 0
            write = counts.get("cache_creation_input_tokens") or 0
            prompt = counts["input_tokens"] + read + write
            # At once, so a stopped answer still bills what it read.
            yield usage()
        elif event["type"] == "content_block_start":
            if event["content_block"]["type"] == "tool_use":
                calls[event["index"]] = {**event["content_block"], "json": ""}
        elif event["type"] == "content_block_delta":
            delta = event["delta"]
            if delta["type"] == "text_delta":
                yield TextDelta(delta["text"])
            elif delta["type"] == "thinking_delta":
                yield ThinkingDelta(delta["thinking"])
            elif delta["type"] == "input_json_delta":
                calls[event["index"]]["json"] += delta["partial_json"]
        elif event["type"] == "message_delta":
            output = event["usage"]["output_tokens"]

    for call in calls.values():
        yield ToolCall(id=call["id"], name=call["name"], arguments=json.loads(call["json"] or "{}"))
    yield usage()


def _stream_on_key(
    model: ModelSpec,
    system_prompt: str,
    messages: list[ChatMessage],
    temperature: float,
    effort: str,
    tools: tuple,
) -> Iterator[StreamEvent]:
    """
    Stream one completion on the API key, yielding deltas then a final Usage.

    Thinking is requested with `display="summarized"` so the reasoning can be
    shown in the UI; the default omits the text entirely, which would render as
    a long unexplained pause before the answer starts.

    Any tools the model asked for are yielded as ToolCall events once the
    response is complete, before the final Usage.
    """
    kwargs: dict = {}

    if tools:
        kwargs["tools"] = _to_api_tools(tools)

    # Effort goes inside output_config, not at the top level. Omitting it leaves
    # the provider on its own default, which differs by model - `medium` on Opus
    # 5.6, `high` on Sonnet 5.5 (the catalogue's `unset_effort`). An empty value
    # sends nothing rather than guessing; a model whose own default is not what
    # the blank position should mean sets `default_effort` in the registry, as
    # Opus 5.6 does.
    if effort:
        kwargs["output_config"] = {"effort": effort}

    # The newest reasoning models reject temperature outright, so it is only
    # sent for models that actually accept it.
    if model.supports_temperature:
        kwargs["temperature"] = temperature

    if model.supports_thinking:
        # Signed thinking is tied to the messages before it, and a long turn trims
        # its oldest tool results (turn._trim_tool_output). Opus 5.6 answers that
        # with a 400, losing the turn. `drop_block` makes the API leave out the
        # thinking the edit invalidated and carry on (llm-catalogue 0015, D4).
        kwargs["thinking"] = {
            "type": "adaptive",
            "display": "summarized",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
        kwargs["extra_headers"] = {"anthropic-beta": THINKING_BINDING_BETA}

    with _client().messages.stream(
        model=model.api_model_name,
        max_tokens=model.max_output_tokens,
        system=system_prompt,
        # Cache the stable prefix (system prompt + prior turns). On a long
        # conversation this is the single biggest cost lever available.
        cache_control={"type": "ephemeral"},
        messages=_to_api_messages(messages),
        **kwargs,
    ) as stream:
        prompt_tokens = cache_read = cache_write = 0

        for event in stream:
            # Prompt tokens are known as soon as the response opens. Emitting
            # them immediately means a cancelled generation still bills the
            # input it consumed, instead of being recorded as free.
            if event.type == "message_start":
                prompt_tokens, cache_read, cache_write = _prompt_usage(event.message.usage)
                yield Usage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=0,
                    cached_prompt_tokens=cache_read,
                    cache_write_tokens=cache_write,
                )

            elif event.type == "content_block_delta":
                if event.delta.type == "text_delta":
                    yield TextDelta(event.delta.text)
                elif event.delta.type == "thinking_delta":
                    yield ThinkingDelta(event.delta.thinking)

            # Carries the running output-token count.
            elif event.type == "message_delta" and event.usage is not None:
                yield Usage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=event.usage.output_tokens,
                    cached_prompt_tokens=cache_read,
                    cache_write_tokens=cache_write,
                )

        final = stream.get_final_message()

    # Tool calls are read off the completed message rather than assembled from
    # `input_json_delta` fragments. The SDK has already done that assembly, and
    # a half-built tool call is of no use to anyone - unlike answer text, there
    # is nothing to show the user until the arguments are complete.
    calls = [
        ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
        for block in final.content
        if block.type == "tool_use"
    ]
    # The thinking that came with them, signed, to be resent in front of them:
    # what streamed above is a summary, and the signature is what carries the
    # reasoning itself back to the model on the next call (research/0057).
    # `redacted_thinking` is the same thing with the summary withheld.
    thinking = tuple(
        block.model_dump(exclude_none=True)
        for block in final.content
        if block.type in ("thinking", "redacted_thinking")
    )
    if calls and thinking:
        yield ReasoningItems(thinking)
    yield from calls

    final_prompt, final_read, final_write = _prompt_usage(final.usage)
    yield Usage(
        prompt_tokens=final_prompt,
        completion_tokens=final.usage.output_tokens,
        cached_prompt_tokens=final_read,
        cache_write_tokens=final_write,
    )


def _prompt_usage(usage) -> tuple[int, int, int]:
    """
    Split Anthropic's input counts into (total, cache reads, cache writes).

    Anthropic reports `input_tokens` as the *uncached remainder*, not the total,
    with the two cache halves alongside it - so the total is the sum of all
    three. Keeping the halves separate is what lets the cost reflect the ~10x
    discount on a cache hit instead of charging every token at full price.
    """
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return usage.input_tokens + cache_read + cache_write, cache_read, cache_write
