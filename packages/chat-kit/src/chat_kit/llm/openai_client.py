"""
Completions for every OpenAI-compatible provider (OpenAI, DeepInfra, Together).

These providers all speak the same chat-completions protocol, so one client
covers them and only the base URL and key differ.
"""

from __future__ import annotations

import json
import logging
from base64 import b64encode
from collections.abc import Iterator
from functools import lru_cache
from typing import TYPE_CHECKING

from chat_kit.constants import PROVIDER_API_KEYS
from chat_kit.lazy import load_openai
from chat_kit.llm.base import (
    ChatMessage,
    ImageContent,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    Usage,
)
from chat_kit.llm.models import OPENAI_COMPATIBLE_BASE_URLS, ModelSpec, Provider

if TYPE_CHECKING:
    import openai

logger = logging.getLogger(__name__)


@lru_cache(maxsize=len(Provider))
def _client(provider: Provider) -> openai.Client:
    # Imported here rather than at module top: the SDK is the largest subtree
    # of the cold-start import, the measured bulk of the ~20s boot (research/
    # debug/2026-08-26-cold-start-23s.md). Nothing needs it until the first
    # completion.
    openai = load_openai()

    base_url = OPENAI_COMPATIBLE_BASE_URLS[provider]
    key = PROVIDER_API_KEYS[provider.value]
    if base_url is None:
        return openai.Client(api_key=key)
    return openai.Client(api_key=key, base_url=base_url)


# A ceiling on output, matching the Anthropic client's. This path previously
# sent none at all, leaving each provider on its own default - which on a
# reasoning model is large, and on a runaway generation is an unbounded bill
# against the user's cap. Streaming means a long answer costs no HTTP timeout
# risk, so this is high enough never to truncate a real reply.
#
# `max_completion_tokens`, not `max_tokens`: the latter is deprecated on the
# newer OpenAI models and excludes reasoning tokens, which would silently
# under-budget any model that thinks before answering.
# The value itself is per model (ModelSpec.max_output_tokens): a shared constant
# could only ever be the smallest model's ceiling, and sending more than a model
# allows is a 400 on every request to it.

OPEN_TAG = "<think>"
CLOSE_TAG = "</think>"


class _ThinkTagSplitter:
    """
    Split a stream that wraps its reasoning in ` thinking... response` tags.

    Reasoning models served over the OpenAI-compatible protocol (DeepSeek R1,
    for one) inline their reasoning in the same content field as the answer.
    Left alone it renders as raw markup in the reply. Routing it to
    ThinkingDelta puts it in the same collapsible block the Anthropic models use.

    The current DeepSeek models stream their reasoning on the separate
    `reasoning_content` delta field instead, handled in `stream_completion`;
    this splitter stays for the older tag-in-content shape, which is how models
    built on the same protocol could just as easily emit it again.

    A tag can be split across chunk boundaries, so anything that might be the
    start of a tag is held back until enough text arrives to decide.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._in_thinking = False

    def feed(self, text: str) -> Iterator[StreamEvent]:
        self._buffer += text
        while self._buffer:
            tag = CLOSE_TAG if self._in_thinking else OPEN_TAG
            index = self._buffer.find(tag)

            if index != -1:
                before, self._buffer = self._buffer[:index], self._buffer[index + len(tag) :]
                if before:
                    yield self._emit(before)
                self._in_thinking = not self._in_thinking
                continue

            # No complete tag. Emit everything that cannot be part of one, and
            # keep the rest until the next chunk resolves it.
            safe = len(self._buffer) - (len(tag) - 1)
            if safe > 0:
                chunk, self._buffer = self._buffer[:safe], self._buffer[safe:]
                yield self._emit(chunk)
            return

    def flush(self) -> Iterator[StreamEvent]:
        """Emit whatever is left once the stream ends."""
        if self._buffer:
            yield self._emit(self._buffer)
            self._buffer = ""

    def _emit(self, text: str) -> StreamEvent:
        return ThinkingDelta(text) if self._in_thinking else TextDelta(text)


class _ToolCallAccumulator:
    """
    Reassemble tool calls from the fragments a stream delivers them in.

    A streamed tool call does not arrive whole. The name and ID come in one
    chunk and the arguments follow as a run of JSON *fragments* - `{"ur`,
    `l": "htt`, and so on - which only parse once concatenated. Several calls
    can be in flight at once, so fragments are keyed by the `index` the provider
    stamps on each one; that index, not the position in the chunk, is what says
    which call a fragment belongs to.

    Nothing is parsed until `flush`, because no prefix of a JSON object is
    itself valid JSON.
    """

    def __init__(self) -> None:
        self._by_index: dict[int, dict[str, str]] = {}

    def feed(self, deltas) -> None:
        for delta in deltas:
            call = self._by_index.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})

            # ID and name are sent once, in the chunk that opens the call; the
            # arguments are the only field that is genuinely fragmented.
            if delta.id:
                call["id"] = delta.id
            if delta.function is None:
                continue
            if delta.function.name:
                call["name"] = delta.function.name
            if delta.function.arguments:
                call["arguments"] += delta.function.arguments

    def flush(self) -> Iterator[ToolCall]:
        """Yield the completed calls, in the order the provider indexed them."""
        for index in sorted(self._by_index):
            call = self._by_index[index]
            raw = call["arguments"].strip()

            try:
                arguments = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                # Truncated or malformed arguments. Passing empty arguments on
                # means the tool rejects the call for its missing parameters and
                # the model gets a message it can act on, which beats aborting a
                # turn the user has already paid for.
                logger.warning("Could not parse tool arguments for %s: %r", call["name"], raw[:200])
                arguments = {}

            yield ToolCall(id=call["id"], name=call["name"], arguments=arguments)


def _to_api_messages(system_prompt: str, messages: list[ChatMessage]) -> list[dict]:
    """
    Render our messages in the OpenAI chat-completions shape.

    Unlike Anthropic, this protocol has a real `tool` role - but one message per
    result, each tagged with the `tool_call_id` it answers, rather than one
    message carrying them all.

    A `tool` message's content is text only on this protocol - OpenAI rejects
    image parts in one - so a picture a tool made follows the results as a
    *user* turn carrying the image, which is the shape every provider on the
    protocol accepts. The sequence tool, user, assistant is well-formed; the
    text on that turn says what the picture is so the model does not read it
    as the user having sent one (research/0041).
    """
    payload: list[dict] = [{"role": "system", "content": system_prompt}]

    for message in messages:
        if message.tool_results:
            payload.extend(
                {
                    "role": "tool",
                    "tool_call_id": result.call_id,
                    "content": result.content,
                }
                for result in message.tool_results
            )
            made = tuple(image for result in message.tool_results for image in result.images)
            if made:
                payload.append(
                    {
                        "role": "user",
                        "content": _image_parts(
                            made, "The image(s) the tool result above refers to."
                        ),
                    }
                )
            continue

        if message.tool_calls:
            payload.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments),
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            )
            continue

        if message.images:
            payload.append(
                {"role": "user", "content": _image_parts(message.images, message.content)}
            )
            continue

        payload.append({"role": message.role, "content": message.content})

    return payload


def _image_parts(images: tuple[ImageContent, ...], text: str) -> list[dict]:
    """
    A user turn with images, as `image_url` parts carrying data URLs.

    A data URL rather than a link: it is the one form every provider on this
    protocol accepts, and it is what DeepInfra's vision models were measured
    with (research/0038). The text goes last, as it does on Anthropic.
    """
    parts: list[dict] = [
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:{image.media_type};base64,{b64encode(image.data).decode('ascii')}"
            },
        }
        for image in images
    ]
    parts.append({"type": "text", "text": text})
    return parts


def stream_completion(
    model: ModelSpec,
    system_prompt: str,
    messages: list[ChatMessage],
    temperature: float,
    effort: str = "",
    tools: tuple = (),
) -> Iterator[StreamEvent]:
    """
    Stream one OpenAI-compatible completion, yielding deltas then a final Usage.

    `include_usage` asks the provider to append a final chunk carrying exact
    token counts, which is what the cost calculation is based on.
    """
    payload = _to_api_messages(system_prompt, messages)

    kwargs: dict = {}
    if tools:
        kwargs["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ]

    if model.supports_temperature:
        kwargs["temperature"] = temperature

    # Spelled `reasoning_effort` here, against Anthropic's nested
    # `output_config.effort`. Only sent when set, so an unset effort leaves the
    # provider on its own default.
    if effort:
        kwargs["reasoning_effort"] = effort

    stream = _client(model.provider).chat.completions.create(
        model=model.api_model_name,
        messages=payload,
        max_completion_tokens=model.max_output_tokens,
        stream=True,
        stream_options={"include_usage": True},
        **kwargs,
    )

    prompt_tokens = 0
    completion_tokens = 0
    cached_tokens = 0
    cache_write_tokens = 0
    provider_cost: float | None = None
    splitter = _ThinkTagSplitter()
    tool_calls = _ToolCallAccumulator()

    for chunk in stream:
        # The final usage chunk carries no choices, so check usage first.
        if chunk.usage is not None:
            prompt_tokens = chunk.usage.prompt_tokens
            completion_tokens = chunk.usage.completion_tokens
            cached_tokens, cache_write_tokens = _cache_tokens(chunk.usage)
            # DeepInfra reports what the request actually cost. Nobody else
            # does, and it is worth more than our own arithmetic: it already
            # accounts for the cache discount and cannot drift out of date the
            # way a hardcoded price can.
            provider_cost = getattr(chunk.usage, "estimated_cost", None)
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta

        # DeepSeek et al. stream their chain of thought on a non-standard field
        # while `content` stays empty - the reasoning passes through the normal
        # deltas only as `reasoning_content`, read off the raw payload because the
        # typed model has no field for it (llm-catalogue's scripts/probe_model.py). Nothing else
        # consumes these tokens, so without this the thinking would be silently
        # dropped instead of reaching the collapsible block.
        reasoning = getattr(delta, "reasoning_content", None)
        if reasoning:
            yield ThinkingDelta(reasoning)
        if delta.content:
            yield from splitter.feed(delta.content)
        if delta.tool_calls:
            tool_calls.feed(delta.tool_calls)

    yield from splitter.flush()
    yield from tool_calls.flush()

    if not prompt_tokens and not completion_tokens:
        # Some providers omit the usage chunk. Rather than silently billing
        # zero, say so - the cap depends on these numbers being real.
        logger.warning(
            "Provider %s returned no usage for model %s; cost will be under-counted",
            model.provider.value,
            model.id,
        )

    yield Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_prompt_tokens=cached_tokens,
        cache_write_tokens=cache_write_tokens,
        provider_cost=provider_cost,
    )


def _cache_tokens(usage) -> tuple[int, int]:
    """
    Cache reads and cache writes out of an OpenAI-compatible usage object.

    Both live under `prompt_tokens_details` and both are subsets of
    `prompt_tokens` (unlike Anthropic, where the total is the sum). Every field
    here is optional and any of them can be null - gpt-5.5 reports no
    cache-write tokens at all, and DeepInfra omits the block entirely on a cold
    request - so each is read defensively and absent means zero.
    """
    details = getattr(usage, "prompt_tokens_details", None)
    if details is None:
        return 0, 0
    return (
        getattr(details, "cached_tokens", 0) or 0,
        getattr(details, "cache_write_tokens", 0) or 0,
    )
