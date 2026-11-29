"""
Completions for OpenAI's models over the Responses API (`/v1/responses`).

OpenAI's reasoning models reject function tools on `/v1/chat/completions`
unless reasoning is off (research/0018). The Responses API takes both, so the
models llm-catalogue flags `tools_need_responses_api` are served here instead of
by openai_client.py - every call, not only the ones that carry tools, so each
model has one protocol. See research/0057.

Three differences from chat completions shape this module:

- **Input is a list of typed items**, not role messages: a tool call is a
  `function_call` item and its result a `function_call_output`, and the result
  can carry an image directly.
- **Reasoning has to be handed back.** Between tool calls the model's reasoning
  is an encrypted item that the next request must resend, or the model redoes
  the work - measured at 132 reasoning tokens re-spent on a two-step loop that
  cost 105 with it. `store=False` keeps nothing at OpenAI, so the items travel
  in our own history: yielded as `ReasoningItems`, kept on the assistant turn by
  the tool loop, and rendered back in front of its calls here.
- **The readable reasoning is a summary**, asked for with `summary: "auto"`.
  The raw chain of thought is never returned.

**Lachlan's ChatGPT plan is asked first** and the API key takes the call when the
plan cannot (`plan.open_responses`, research/0072). The request is the same on
both. Reasoning the plan wrote is silently ignored by the API, so a turn that
falls back between two of its calls redoes that thinking; nothing fails.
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
from chat_kit.llm import plan
from chat_kit.llm.base import (
    ChatMessage,
    ImageContent,
    ReasoningItems,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    Usage,
)
from chat_kit.llm.models import ModelSpec, Provider

if TYPE_CHECKING:
    import openai

logger = logging.getLogger(__name__)

# The SDK's own default, stated because the plan-first opener takes one timeout
# for whichever side answers.
REQUEST_TIMEOUT_SECONDS = 600


@lru_cache(maxsize=1)
def _client() -> openai.Client:
    # Imported here for the cold-start reason openai_client.py gives.
    openai = load_openai()
    return openai.Client(api_key=PROVIDER_API_KEYS[Provider.OPENAI.value])


def _to_input_items(messages: list[ChatMessage]) -> list[dict]:
    """
    Render our messages as Responses input items.

    An assistant turn that called tools becomes its carried reasoning, then what
    it said, then one `function_call` per call - the order the model produced
    them in. Each tool result is a `function_call_output` naming its call.
    """
    items: list[dict] = []
    for message in messages:
        if message.tool_results:
            items.extend(
                {
                    "type": "function_call_output",
                    "call_id": result.call_id,
                    "output": (
                        [
                            {"type": "input_text", "text": result.content},
                            *_image_parts(result.images),
                        ]
                        if result.images
                        else result.content
                    ),
                }
                for result in message.tool_results
            )
            continue

        if message.tool_calls:
            items.extend(message.reasoning_items)
            if message.content:
                items.append({"role": "assistant", "content": message.content})
            items.extend(
                {
                    "type": "function_call",
                    "call_id": call.id,
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                }
                for call in message.tool_calls
            )
            continue

        if message.images:
            items.append(
                {
                    "role": "user",
                    "content": [
                        *_image_parts(message.images),
                        {"type": "input_text", "text": message.content},
                    ],
                }
            )
            continue

        items.append({"role": message.role, "content": message.content})
    return items


def _image_parts(images: tuple[ImageContent, ...]) -> list[dict]:
    """Images as `input_image` parts carrying data URLs, as openai_client.py sends them."""
    return [
        {
            "type": "input_image",
            "image_url": f"data:{image.media_type};base64,{b64encode(image.data).decode('ascii')}",
        }
        for image in images
    ]


def _reasoning_item(item) -> dict:
    """
    A finished reasoning item, in the shape the next request accepts it back.

    Only the fields the API needs: its id, the summary (required on input) and
    the encrypted content that is the reasoning itself.
    """
    return {
        "type": "reasoning",
        "id": item.id,
        "summary": [part.model_dump() for part in item.summary],
        "encrypted_content": item.encrypted_content,
    }


def _parse_arguments(item) -> dict:
    """A call's arguments as an object; empty, and logged, if they do not parse."""
    raw = (item.arguments or "").strip()
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        # As in openai_client.py: the tool rejects the call for its missing
        # parameters and the model gets a message it can act on.
        logger.warning("Could not parse tool arguments for %s: %r", item.name, raw[:200])
        return {}


def stream_completion(
    model: ModelSpec,
    system_prompt: str,
    messages: list[ChatMessage],
    temperature: float,
    effort: str = "",
    tools: tuple = (),
) -> Iterator[StreamEvent]:
    """
    Stream one Responses completion: deltas, then the reasoning to carry and the
    tool calls, then a final Usage.

    The system prompt goes in `instructions`, which leads the cached prefix just
    as the system message does on chat completions.
    """
    # The summary is asked for at every effort; at `none` there is simply no
    # reasoning to summarise (probed: accepted, nothing returned). Effort is sent
    # only when set, so an unset one leaves the model on its own default.
    reasoning: dict = {"summary": "auto"}
    if effort:
        reasoning["effort"] = effort

    request: dict = {
        "model": model.api_model_name,
        "instructions": system_prompt,
        "input": _to_input_items(messages),
        "reasoning": reasoning,
        "max_output_tokens": model.max_output_tokens,
        # Nothing kept at OpenAI; the reasoning comes back encrypted for us to
        # carry instead (module docstring).
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "stream": True,
    }
    if tools:
        request["tools"] = [
            {
                "type": "function",
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
                # Off, because strict mode demands every property be required and
                # `additionalProperties: false` on every object - a rewrite of
                # schemas the other providers take as they are.
                "strict": False,
            }
            for t in tools
        ]
    if model.supports_temperature:
        # The plan refuses `temperature`, so a model that takes one goes straight to
        # the key rather than through a refusal on every call. No catalogued OpenAI
        # model does today (research/0072).
        request["temperature"] = temperature
        stream = _client().responses.create(**request, timeout=REQUEST_TIMEOUT_SECONDS)
        on_plan = False
    else:
        stream, on_plan = plan.open_responses(request, _client(), REQUEST_TIMEOUT_SECONDS)

    reasoning_items: list[dict] = []
    calls: list[ToolCall] = []
    usage = None
    thought = False

    for event in stream:
        if event.type == "response.output_text.delta":
            yield TextDelta(event.delta)
        elif event.type == "response.reasoning_summary_part.added":
            # A summary arrives in parts, each opening with its own bold heading;
            # a blank line keeps them from running together in the thinking block.
            if thought:
                yield ThinkingDelta("\n\n")
        elif event.type == "response.reasoning_summary_text.delta":
            thought = True
            yield ThinkingDelta(event.delta)
        elif event.type == "response.output_item.done":
            if event.item.type == "reasoning":
                reasoning_items.append(_reasoning_item(event.item))
            elif event.item.type == "function_call":
                calls.append(
                    ToolCall(
                        id=event.item.call_id,
                        name=event.item.name,
                        arguments=_parse_arguments(event.item),
                    )
                )
        elif event.type in ("response.completed", "response.incomplete"):
            # Incomplete is the output ceiling reached: still a real, billed
            # response, with usage on it.
            usage = event.response.usage
            if event.type == "response.incomplete":
                logger.warning(
                    "Incomplete response from %s: %s",
                    model.id,
                    event.response.incomplete_details,
                )
        elif event.type in ("response.failed", "error"):
            raise RuntimeError(f"OpenAI Responses stream failed for {model.id}: {event}")

    # Carried only when there is a call to carry it with: reasoning is resent in
    # front of its tool calls, and a final answer is not resent at all.
    if calls and reasoning_items:
        yield ReasoningItems(tuple(reasoning_items))
    yield from calls

    if usage is None:
        logger.warning("No usage from %s; cost will be under-counted", model.id)
        yield Usage(prompt_tokens=0, completion_tokens=0)
        return

    details = usage.input_tokens_details
    # Subsets of `input_tokens`, as on chat completions.
    cached = getattr(details, "cached_tokens", 0) or 0
    written = getattr(details, "cache_write_tokens", 0) or 0
    yield Usage(
        prompt_tokens=usage.input_tokens,
        # Reasoning tokens are inside `output_tokens` and billed as output.
        completion_tokens=usage.output_tokens,
        cached_prompt_tokens=cached,
        cache_write_tokens=written,
        # Priced here, where it is known which side answered: the same sum the
        # turn bills the user, credited to the plan when the plan took the call.
        plan_cost=(
            model.cost(usage.input_tokens, usage.output_tokens, cached, written) if on_plan else 0.0
        ),
    )
