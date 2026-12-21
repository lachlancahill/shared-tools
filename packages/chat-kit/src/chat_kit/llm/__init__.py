"""
LLM layer: one entry point that dispatches to the right provider client.
"""

import logging
from collections.abc import Iterator
from dataclasses import replace

from chat_kit.llm import anthropic_client, openai_client, openai_responses_client
from chat_kit.llm.anthropic_client import finish_turn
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
from chat_kit.llm.models import (
    AVAILABLE_MODELS,
    ModelSpec,
    Provider,
    default_model_id,
    get_model,
    title_model_id,
)

logger = logging.getLogger(__name__)

__all__ = [
    "AVAILABLE_MODELS",
    "ChatMessage",
    "ImageContent",
    "ModelSpec",
    "ReasoningItems",
    "StreamEvent",
    "TextDelta",
    "ThinkingDelta",
    "ToolCall",
    "ToolResult",
    "Usage",
    "generate_title",
    "default_model_id",
    "finish_turn",
    "get_model",
    "stream_completion",
]

TITLE_SYSTEM_PROMPT = (
    "You generate short chat conversation titles. Reply with only the title, at most "
    "four words, no punctuation, no quotes. Do not include the word 'chat'."
)


def stream_completion(
    model: ModelSpec,
    system_prompt: str,
    messages: list[ChatMessage],
    temperature: float,
    effort: str = "",
    tools: tuple = (),
) -> Iterator[StreamEvent]:
    """
    Stream a completion from whichever provider serves this model.

    Three implementations, because Anthropic, OpenAI's Responses API and the
    OpenAI-compatible chat-completions providers genuinely speak different
    protocols - this is the one place that difference is expressed.

    `effort` is validated here rather than in each client: a value the model
    does not accept is a 400 from the provider, and the stored value can outlive
    the registry entry that allowed it (a model losing `xhigh`, or a
    conversation moved to a model with a narrower set). Dropping an unsupported
    value costs the caller the setting; sending it costs them the request.

    It drops to the model's `default_effort`, not to "": on a model where an
    absent parameter means *no thinking* (the DeepSeek V4 checkpoints), "" is
    the weakest setting rather than a neutral one, and a stored `max` from a
    predecessor that offered it would otherwise silently turn thinking off.
    Landing on the default is where the UI's blank position lands too.
    """
    if effort and effort not in model.supported_efforts:
        logger.warning(
            "Dropping effort %r: %s accepts %s",
            effort,
            model.id,
            model.supported_efforts or "no effort setting",
        )
        effort = model.default_effort

    # Same reasoning as effort, one step earlier: a model that cannot tool-call
    # either errors or ignores the parameter, and both are worse than answering
    # without tools. The registry records which models were measured to support
    # them.
    if tools and not model.supports_tools:
        logger.warning("Dropping tools: %s does not support tool calling", model.id)
        tools = ()

    # And the same again for images. A conversation can move to a model that
    # cannot see them after they were attached, and DeepInfra answers an image
    # sent to such a model with a 405, not by ignoring it (research/0038). The
    # route already skips loading them for such a model, and the image tool
    # only attaches a picture to its result for a model that can see it; this
    # is the guard that holds whichever way the history was built.
    if not model.supports_images and any(_carries_images(m) for m in messages):
        logger.warning("Dropping images: %s cannot see them", model.id)
        messages = [_without_images(m) if _carries_images(m) else m for m in messages]

    if model.provider is Provider.ANTHROPIC:
        client = anthropic_client
    elif model.uses_responses_api:
        client = openai_responses_client
    else:
        client = openai_client
    return client.stream_completion(model, system_prompt, messages, temperature, effort, tools)


def _carries_images(message: ChatMessage) -> bool:
    return bool(message.images) or any(r.images for r in message.tool_results)


def _without_images(message: ChatMessage) -> ChatMessage:
    return replace(
        message,
        images=(),
        tool_results=tuple(replace(r, images=()) for r in message.tool_results),
    )


def generate_title(first_message: str) -> tuple[str, ModelSpec, Usage]:
    """
    Name a conversation from its opening message.

    Runs on the cheapest capable model and drains the stream for its text -
    titles are short, so the streaming path is reused rather than maintaining a
    second non-streaming code path.

    Returns the usage alongside the title, and the model that produced it,
    because this is a real billable call on a different model to the
    conversation's own. It used to discard the Usage event entirely, which made
    every new conversation quietly spend money that no cap ever saw.
    """
    model = get_model(title_model_id())
    pieces: list[str] = []
    usage = Usage(prompt_tokens=0, completion_tokens=0)

    for event in stream_completion(
        model,
        TITLE_SYSTEM_PROMPT,
        [ChatMessage(role="user", content=first_message[:2000])],
        temperature=0.0,
    ):
        if isinstance(event, TextDelta):
            pieces.append(event.text)
        elif isinstance(event, Usage):
            usage = event

    title = "".join(pieces).strip().strip('"').strip(".")
    return title or "New Chat", model, usage
