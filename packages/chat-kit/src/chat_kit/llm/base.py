"""
The common streaming interface both provider clients implement.

A completion is modelled as an iterator of small events rather than a string,
so the route can forward each one to the browser as it arrives and still get
exact token counts at the end.
"""

from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class TextDelta:
    """A chunk of the visible answer."""

    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    """A chunk of the model's summarized reasoning, shown in a separate block."""

    text: str


@dataclass(frozen=True)
class ToolCall:
    """
    The model asking for one tool to be run.

    `id` is the provider's own correlation ID; the result must be sent back
    carrying it, or the provider rejects the next request. `arguments` is the
    already-parsed object - both providers transmit it as a JSON string, and
    parsing it at the client boundary means the tool layer never sees JSON.
    """

    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ImageContent:
    """
    One image the provider will be sent, as bytes.

    Attached to a user turn (an upload) or to a tool result (a picture the
    generate_image tool made). Bytes rather than a URL or a storage path,
    because base64 in the request is the one shape every provider here accepts:
    Anthropic and OpenAI both take it natively and DeepInfra speaks OpenAI's
    form. The bytes are Pillow's output, already shrunk to fit MAX_IMAGE_EDGE
    (chat_kit/images.py), so one of these is a few hundred kilobytes, not a
    phone's original.
    """

    media_type: str
    data: bytes


@dataclass(frozen=True)
class ToolResult:
    """
    What a tool produced, on its way back to the model.

    `images` is the picture a tool made, for a model that can see it - set only
    when the model being called has `supports_images`, for the same reason a
    user turn's images are (research/0038): a provider answers an image sent to
    a text-only model with an error, not by ignoring it. Each client renders it
    in its own way; see research/0041.
    """

    call_id: str
    name: str
    content: str
    images: tuple[ImageContent, ...] = ()
    # Whether the tool did not do what it was asked, by its own account: shown on
    # the step, and never read by the model, whose account is `content`.
    failed: bool = False


@dataclass(frozen=True)
class ReasoningItems:
    """
    Reasoning the provider needs handed back with the tool calls it came with.

    Both frontier APIs return a model's reasoning between tool calls in a form
    only they can read - OpenAI's Responses API as encrypted items, Anthropic as
    signed thinking blocks - and what we display is a summary of it. The next
    request has to resend them, or the model redoes that reasoning without its
    own earlier working (research/0057). They are opaque here: yielded before
    the calls, kept on the assistant turn as `ChatMessage.reasoning_items` by the
    tool loop, and rendered back only by the client that produced them.
    """

    items: tuple[dict, ...]


@dataclass(frozen=True)
class Usage:
    """
    Final token counts, as reported by the provider.

    These are the numbers the provider bills on, so they are what we bill the
    user's cap against - counting locally would be an approximation of a number
    the provider already tells us exactly.

    Prompt tokens are split three ways because they are *priced* three ways.
    Every provider here charges roughly a tenth for a token served from the
    prompt cache and a quarter extra for one written to it, so a single total
    would overstate a cached conversation by up to 10x - which matters a great
    deal now that the tool loop resends the whole conversation each iteration.

    `prompt_tokens` is the total; the other two are subsets of it, and what is
    left over is charged at full price.
    """

    prompt_tokens: int
    completion_tokens: int
    # Served from the provider's prompt cache, at roughly a tenth of the price.
    cached_prompt_tokens: int = 0
    # Written to the prompt cache, at a premium over the base price.
    cache_write_tokens: int = 0
    # What the provider itself says the request cost, when it says so at all.
    # DeepInfra returns this and nobody else does; where it exists it is the
    # authoritative number and beats anything computed from a price table that
    # can drift. None means "not reported - work it out from the tokens".
    provider_cost: float | None = None
    # How much of the call's cost Lachlan's ChatGPT or Claude plan paid instead of
    # the API key (research/0072, shared-tools 0024): all of it or none, at the API's
    # price. The user is charged the same either way; this only records who was billed.
    plan_cost: float = 0.0


# A provider stream yields deltas as they arrive, then any reasoning to carry
# and the ToolCalls the model asked for, then exactly one Usage last.
StreamEvent = TextDelta | ThinkingDelta | ReasoningItems | ToolCall | Usage
CompletionStream = Iterator[StreamEvent]


@dataclass(frozen=True)
class ChatMessage:
    """
    One turn of conversation, provider-agnostic.

    A plain turn is a role and some text. Two extra shapes exist for the tool
    loop, and each provider renders them in its own way:

    * an assistant turn that requested tools carries `tool_calls`, and its
      `content` may be empty (a model can call a tool without saying anything);
    * a `role="tool"` turn carries `tool_results` and no content;
    * a user turn may carry `images` alongside its text.

    They are optional fields on one dataclass rather than separate classes
    because every consumer - the history list, the Firestore layer, both
    clients - already handles ChatMessage, and a union would make each of them
    branch.
    """

    role: str  # "user", "assistant" or "tool"
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    # Images the user attached to this turn, in the order they were attached.
    # Only ever set on a `user` turn, and only when the model being called can
    # see them - the route leaves this empty for a model that cannot, because
    # DeepInfra answers an image sent to such a model with a 405 rather than by
    # ignoring it (research/0038).
    images: tuple[ImageContent, ...] = ()
    # On an assistant turn that called tools: the reasoning its provider asked to
    # have resent with those calls (ReasoningItems). Lives only for the turn -
    # it is never stored, and a client that did not produce it ignores it.
    reasoning_items: tuple[dict, ...] = ()
