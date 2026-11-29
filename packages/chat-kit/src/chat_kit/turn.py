"""
One assistant turn: the tool loop, run inside the request that asked for it.

This is the architectural centre of the app. The LLM call happens *inside* the
request and is streamed to the browser over that same connection as Server-Sent
Events; `routes/stream.py` resolves everything that needs the request context
and hands a `Turn` over to be iterated.

The previous design ran generation in a background thread, stored partial text
in a process-local dict, and had the browser poll once a second. That could not
work correctly on Cloud Run - the dict was invisible to the other gunicorn
worker, CPU is throttled outside request scope, and a scaled-to-zero instance
could vanish mid-generation. Streaming inside the request fixes all three at
once, and needs no paid infrastructure to do it.

A `Turn` is a class rather than one long generator function because a turn has
state that several steps change - the answer so far, the tokens banked, what has
been spent, how many messages it has closed - and as closures over `nonlocal`
variables that state was hard to follow and harder to change safely.
"""

import json
import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

from chat_kit import constants, legal
from chat_kit.data import conversations, live
from chat_kit.data.conversations import Conversation
from chat_kit.data.users import User
from chat_kit.lazy import google_exceptions
from chat_kit.llm import (
    ChatMessage,
    ReasoningItems,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolResult,
    Usage,
    stream_completion,
)
from chat_kit.llm.models import ModelSpec
from chat_kit.tools import CODE_TOOLS, ToolContext, ToolSpec, run_tool, shown

logger = logging.getLogger(__name__)

# Which tools reach the sandbox service: the code environment, and - since
# 0028 - fetch_url and browse, which moved there too. Used only to decide when
# to tell the browser the environment is starting: that service scales to zero
# and its image is heavy (polars now, a browser soon), so the first call in a
# conversation waits for a real cold start, which without a status frame is
# several silent seconds that read as a hang. See research/0023 and 0028.
# view_image reads the bucket directly, so its first call starts nothing.
SANDBOX_TOOL_NAMES = (frozenset(tool.name for tool in CODE_TOOLS) - {"view_image"}) | {
    "fetch_url",
    "browse",
}

# The tools that show the model web addresses. Their segments always say which,
# even when none, so an answer's links can be judged by a complete record: an
# older segment has no `sources` at all and is never read as "not seen".
WEB_TOOL_NAMES = frozenset({"web_search", "fetch_url", "browse"})

# What the model is told when the loop has to end, by which budget ran out.
#
# Each of these is delivered by *appending a user turn*, not by withholding the
# tools. Withholding them would be the obvious way and is the expensive one: tool
# definitions serialise ahead of everything else, so changing the tool list
# invalidates the tool, system and message caches at once. Measured on
# claude-sonnet-5, dropping the tools turned a 14,188-token cache read into a
# 13,521-token cache *write* - about 12x, at the point where context is longest.
# Appending to the end leaves the whole cached prefix intact (research/0019).
FINAL_PASS_INSTRUCTIONS = {
    "iterations": (
        "You have reached the limit on tool calls for this turn. Answer now using what "
        "you already have, and say what you could not confirm."
    ),
    "time": (
        "This turn has run out of time for further research. Answer now using what you "
        "already have, and say what you could not confirm."
    ),
    "spend": (
        "This turn has reached its spending limit. Answer now using what you already "
        "have, and say what you could not confirm."
    ),
}


def sse(event: str, data: dict) -> str:
    """Format one Server-Sent Event."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def estimate_tokens(chars: int) -> int:
    """
    Tokens for this many characters of prompt, at a deliberately low rate, so
    the estimate errs toward refusing early (constants.CHARS_PER_TOKEN_ESTIMATE).
    """
    return chars // constants.CHARS_PER_TOKEN_ESTIMATE


def context_room(model: ModelSpec) -> int:
    """
    How many estimated tokens of conversation this model can hold before a turn
    is refused: its window, less the most one turn can add - the model's own
    output ceiling, plus the tool output the loop holds before it starts
    trimming. The context meter in the composer measures against this, so a full
    ring is the point `fits_context` starts refusing.
    """
    turn_room = model.max_output_tokens + estimate_tokens(constants.TOOL_OUTPUT_CHAR_BUDGET)
    return model.context_tokens - turn_room


def offered(model: ModelSpec, tools: tuple[ToolSpec, ...]) -> frozenset[str]:
    """
    The names of the tools a request to `model` carries: what a replayed past call
    may name (research/0074, R2). None for a model that cannot use tools, whose
    request is sent without them (`llm.stream_completion`).
    """
    return frozenset(spec.name for spec in tools) if model.supports_tools else frozenset()


def message_chars(message: ChatMessage) -> int:
    """
    How much of the prompt one history message is, in characters: its text, and
    the calls and results it carries. Since past turns' tool work is replayed
    (research/0074, R2), counting `content` alone would let a long project
    conversation through `fits_context` and fail at the provider instead.
    """
    calls = sum(len(call.name) + len(json.dumps(call.arguments)) for call in message.tool_calls)
    return len(message.content) + calls + sum(len(r.content) for r in message.tool_results)


def fits_context(model: ModelSpec, system_prompt: str, history: list[ChatMessage]) -> bool:
    """
    Whether this conversation, plus the room one turn needs, fits the model's window.

    The conversation is sent whole (research/0046), so something has to say when
    it has grown past what the model can read - and it has to say so before the
    turn starts, when refusing costs nothing, rather than as a provider 400
    partway through an answer.
    """
    chars = len(system_prompt) + sum(message_chars(message) for message in history)
    return estimate_tokens(chars) <= context_room(model)


def _add_usage(banked: Usage, current: Usage) -> Usage:
    """
    Add the in-flight call's usage to what earlier loop iterations finished with.

    A provider's Usage is the running total for *its own* call, so the loop has
    to bank each iteration and add rather than replace - otherwise a turn that
    called tools bills only its last model call. `provider_cost` accumulates the
    same way, but stays None until some iteration actually reports one, because
    None and 0.0 mean very different things to the caller.
    """
    cost = banked.provider_cost
    if current.provider_cost is not None:
        cost = (cost or 0.0) + current.provider_cost

    return Usage(
        prompt_tokens=banked.prompt_tokens + current.prompt_tokens,
        completion_tokens=banked.completion_tokens + current.completion_tokens,
        cached_prompt_tokens=banked.cached_prompt_tokens + current.cached_prompt_tokens,
        cache_write_tokens=banked.cache_write_tokens + current.cache_write_tokens,
        provider_cost=cost,
        plan_cost=banked.plan_cost + current.plan_cost,
    )


def _append_delta(segments: list[dict], kind: str, text: str) -> None:
    """
    Add a streamed delta to the open segment of that kind, opening one if needed.

    Segments are how the answer keeps its shape. A turn that thinks, searches,
    comments, thinks again and then answers used to be stored as one flat string
    plus one pile of reasoning, so the UI could only ever show every tool call in
    a block above every word of prose and all of the reasoning above that - the
    model's running commentary arrived attached to nothing. Appending here means
    the boundaries are recorded where they actually happened.

    `kind` is "text" or "thinking"; both merge the same way, and a delta of one
    kind closes the other's open segment simply by not matching it.
    """
    if segments and segments[-1]["type"] == kind:
        segments[-1]["text"] += text
    else:
        segments.append({"type": kind, "text": text})


def _segment_text(segments: list[dict], kind: str) -> str:
    """
    One kind of segment flattened into a single string, for storage.

    Derived rather than accumulated alongside `segments`, so there is only one
    place each is recorded and the two cannot drift apart. The flattened answer
    is also what re-enters the model's context; the flattened reasoning is what
    the pre-interleaving display shape reads.

    Segments are separated by a blank line. Joined with nothing, what a model said
    before a tool call ran straight into the answer ("...the first option.Updated
    the Word pack"), and the model was shown that run-on text as its own past turn
    (research/0074, finding 4). The display already separates them.
    """
    return "\n\n".join(s["text"] for s in segments if s["type"] == kind and s["text"].strip())


def failure_message(error: Exception, model: ModelSpec) -> str:
    """
    What the user is told when a turn fails, saying what happened where it is knowable.

    A usage or rate limit is the one failure where trying again is the wrong advice:
    on 2026-11-20 "Please try again" got the same message sent three times into a
    limit that lasts hours (research/0074, finding 8). So a limit says to switch
    model, and everything else keeps the generic message.
    """
    # Imported here, on the failure path only: neither SDK is loaded at startup.
    import anthropic
    import openai

    limited = isinstance(error, openai.RateLimitError | anthropic.RateLimitError)
    # The ChatGPT plan's limit is a plain `APIError` raised mid-stream, and an
    # error event becomes a `RuntimeError` naming it; the words are what is shared.
    if limited or "usage limit" in str(error).lower():
        return f"{model.display_name} is unavailable for a while (usage limit). Try another model."
    return "The model failed to respond. Please try again."


def _cost_of(model: ModelSpec, usage: Usage) -> float:
    """
    What a call actually cost.

    The provider's own figure wins where there is one (DeepInfra reports it);
    otherwise it is computed from the token counts with the cache discount
    applied, which is the difference between billing a cached conversation once
    and billing it about ten times over (research/0019).
    """
    if usage.provider_cost is not None:
        return usage.provider_cost
    return model.cost(
        usage.prompt_tokens,
        usage.completion_tokens,
        usage.cached_prompt_tokens,
        usage.cache_write_tokens,
    )


def _stop_reason(
    iteration: int,
    deadline: float,
    spent: float,
    remaining_cap: float | None,
) -> str | None:
    """
    Whether this pass must be the last one, and which budget ran out.

    Three budgets rather than one, because at 200 iterations the iteration count
    is the least likely of the three to bind. A turn that searches deeply will
    run out of wall clock (Cloud Run kills the request at 1800s) or out of the
    user's remaining spend long before it runs out of turns, and both of those
    end with nothing delivered unless they are checked for.
    """
    if iteration >= constants.MAX_TOOL_ITERATIONS:
        return "iterations"
    if time.monotonic() >= deadline:
        return "time"
    if remaining_cap is not None and spent >= remaining_cap:
        return "spend"
    return None


def _trim_tool_output(history: list[ChatMessage], indices: list[int], total: int) -> int:
    """
    Shrink the oldest tool results in this turn until the budget is met again.

    A long turn can hold more tool output than the model's context window: 200
    iterations of a 50,000-character fetch is ~2.5M tokens. Trimming oldest-first
    keeps the results the model is currently working with intact and throws away
    the ones it has already read and summarised.

    This does invalidate the prompt cache from the trimmed message onwards, which
    is a real cost - but it is paid only on turns long enough to be heading for a
    provider error, where the alternative is losing the turn outright. The newest
    result is never trimmed: the model asked for it and has not seen it yet.

    Returns the new total. `indices` is mutated - a trimmed message is dropped
    from it, because there is nothing left to reclaim from it.
    """
    while total > constants.TOOL_OUTPUT_CHAR_BUDGET and len(indices) > 1:
        index = indices.pop(0)
        message = history[index]

        trimmed = tuple(
            ToolResult(
                call_id=result.call_id,
                name=result.name,
                content=(
                    result.content[: constants.TOOL_RESULT_PREVIEW_CHARS]
                    + f"\n\n[trimmed from {len(result.content)} characters to fit the "
                    "context window; it was read in full at the time]"
                ),
            )
            for result in message.tool_results
        )
        freed = sum(len(r.content) for r in message.tool_results) - sum(
            len(r.content) for r in trimmed
        )
        if freed <= 0:
            continue

        history[index] = ChatMessage(role="tool", content="", tool_results=trimmed)
        total -= freed
        logger.info("Trimmed %d characters of tool output to stay inside the context", freed)

    return total


def _bill(user_id: str, conversation_id: str, model: ModelSpec, usage: Usage, cost: float) -> None:
    """Add one billed call to the user's running totals and the usage log."""
    user = User.get_by_id(user_id)
    if user is not None:
        user.record_usage(
            usage.prompt_tokens,
            usage.completion_tokens,
            cost,
            conversation_id,
            model.id,
            cached_prompt_tokens=usage.cached_prompt_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            plan_cost=usage.plan_cost,
        )


def _persist(
    conversation_id: str,
    user_id: str,
    model: ModelSpec,
    segments: list[dict],
    usage: Usage,
    tool_cost: float = 0.0,
    created_at: datetime | None = None,
    store: bool = True,
    read_ids: list[str] | None = None,
    stopped: bool = False,
    message_id: str = "",
    effort: str = "",
) -> float:
    """
    Bill the tokens the assistant's message used, then store it.

    Called on every exit path - normal completion, client disconnect, and
    provider error - because in all three cases tokens were consumed and the
    user should see whatever text was produced. A turn cancelled mid-search
    keeps its segments, so the tool calls it already paid for are still there
    when the conversation is reopened.

    **Billed first**, because the store is the step that can fail - Firestore
    refuses a document over 1 MiB, which a long, reasoning-heavy turn can reach
    - and the tokens were spent whether or not the message could be kept. The
    other order billed such a turn nothing at all.

    `tool_cost` is what the turn's tools spent on their own account - image
    generation is billed per call by its provider (research/0040) - and it is
    added to the message's cost and the user's usage exactly as the tokens are.

    `created_at` dates a stopped turn's message to before the stop; see
    `Turn.live_at`. `store` False bills the message without keeping it, for a
    stopped turn whose question has gone since; see `Turn._persist`.
    `message_id` names the message before it is written, so the browser can be
    told it (the Word button needs it: research/0074, R3).

    The answer and the reasoning are both flattened out of `segments`, which is
    the only record of either. The flat fields stay because they are what the
    model's context takes and what a message stored before segments existed
    renders from.
    """
    text = _segment_text(segments, "text")
    if not text and not usage.completion_tokens and not segments:
        return 0.0

    # A generation cancelled part-way through may never deliver a final usage
    # count - the OpenAI-compatible providers only send it in a trailing chunk
    # that an aborted stream never reaches. Those tokens were still generated
    # and still billed to us, so estimate rather than record the request as
    # free. Roughly four characters per token is the usual rule of thumb.
    completion_tokens = usage.completion_tokens
    if completion_tokens == 0 and text:
        completion_tokens = max(1, len(text) // 4)
        logger.info(
            "No completion usage reported for %s; estimated %d tokens from %d characters",
            conversation_id,
            completion_tokens,
            len(text),
        )
    billed = Usage(
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=completion_tokens,
        cached_prompt_tokens=usage.cached_prompt_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        provider_cost=usage.provider_cost,
        plan_cost=usage.plan_cost,
    )

    # What the request actually cost. A cancelled generation is the one case the
    # provider's own figure can't cover: it arrives in the same trailing chunk as
    # the token counts, so an aborted stream has neither and falls through to the
    # computed cost, carrying the completion estimate made above.
    cost = _cost_of(model, billed) + tool_cost

    _bill(user_id, conversation_id, model, billed, cost)
    if not store:
        return cost
    conversations.add_message(
        conversation_id,
        "assistant",
        text,
        thinking=_segment_text(segments, "thinking"),
        segments=segments,
        prompt_tokens=billed.prompt_tokens,
        completion_tokens=completion_tokens,
        cost=cost,
        created_at=created_at,
        read_ids=read_ids,
        stopped=stopped,
        message_id=message_id,
        model_id=model.id,
        effort=effort,
    )
    return cost


class Turn:
    """
    One request's worth of assistant work, iterated as SSE frames by `run`.

    Everything that needed the request context was resolved before this was
    built, because the generator outlives the parts of the request that are
    safe to touch.
    """

    def __init__(
        self,
        *,
        conversation: Conversation,
        is_new: bool,
        user_id: str,
        model: ModelSpec,
        system_prompt: str,
        history: list[ChatMessage],
        message: str,
        image_records: list[dict],
        temperature: float,
        effort: str,
        tools: tuple[ToolSpec, ...],
        tool_context: ToolContext,
        remaining_cap: float | None,
    ):
        self.conversation = conversation
        self.is_new = is_new
        self.user_id = user_id
        self.model = model
        self.system_prompt = system_prompt
        self.history = history
        # What the next turn will start from, as `fits_context` counts it: the
        # system prompt and every stored message's text. Grows with each message
        # this turn stores, and goes out on `done` for the context meter. Tool
        # results are not counted because they are not stored - they never
        # re-enter the context after this turn.
        self.context_chars = len(system_prompt) + sum(message_chars(m) for m in history)
        self.message = message
        self.image_records = image_records
        # Named before it is written, so the first frame can tell the browser
        # which stored message its bubble is - that is what Edit acts on.
        self.message_id = uuid4().hex
        # The user message the open assistant message answers: this one, until a
        # queued follow-up splits the turn.
        self.question_id = self.message_id
        self.temperature = temperature
        self.effort = effort
        self.tools = tools
        self.tool_context = tool_context
        # Headroom against the spend cap, captured once in request scope. The
        # loop compares its own running cost against this rather than re-reading
        # the user each iteration. None means no cap.
        self.remaining_cap = remaining_cap

        # The answer in arrival order: reasoning, text and tool calls interleaved
        # exactly as they happened, which is what lets the UI render them that
        # way both live and on reload.
        self.segments: list[dict] = []
        # Two halves of the token count, because a provider's Usage is the
        # running total for *its own* call: `banked` is everything earlier
        # iterations finished with, `usage` adds the call in flight. Adding them
        # is what keeps a cancelled tool loop from billing only its last step.
        self.banked = Usage(prompt_tokens=0, completion_tokens=0)
        self.usage = self.banked
        # What the assistant messages *already closed by a queued follow-up*
        # cost. A split turn writes several messages, and both the spend budget
        # and the `done` frame have to see the sum of them.
        self.spent = 0.0
        # How many assistant messages this turn has closed; a watching browser
        # reloads when it moves (data/live.py).
        self.part = 0
        self.failed = False
        self.stopped = False
        # Billing precedes storage; never retry an attempted persistence after a
        # write failure, which would bill the same tokens a second time.
        self.persistence_started = False
        # The live record's version, which every write to it must present: a
        # record deleted by a Stop, or replaced by another turn's, refuses it
        # (data/live.py). None until `live.start`.
        self.live_version = None
        # When the record last confirmed this turn was live, or the turn last
        # wrote a user message, whichever is later. A stopped turn's message is
        # dated here rather than when the stop was noticed, which can be minutes
        # later - by which time the user may have asked something else, and
        # messages sort by `created_at`. Set once the record exists.
        self.live_at: datetime | None = None

        # When this stream opened, which is what separates a follow-up queued
        # against *this* turn from one left behind by a stream that died.
        self.stream_started = datetime.now(UTC)
        # When the queue was last read. Zero means "at the first opportunity";
        # see QUEUE_POLL_INTERVAL_SECONDS for why reads after that are spaced.
        self.last_queue_poll = 0.0
        # `live.start` counts as the first checkpoint, and resets this.
        self.last_checkpoint = time.monotonic()

        # The three budgets the loop runs against, besides the iteration count.
        # `deadline` is wall clock so a long turn still ends inside Cloud Run's
        # request timeout; the character count keeps a deep turn inside the
        # model's context window.
        self.deadline = time.monotonic() + constants.TOOL_LOOP_TIME_BUDGET_SECONDS
        self.tool_output_chars = 0
        self.tool_message_indices: list[int] = []
        # Whether the browser has been told the code environment is starting,
        # so it is said once per turn rather than on every call.
        self.environment_started = False
        # The id of the last assistant message stored with prose in it, sent on the
        # `queued` and `done` frames so the browser can offer it as a Word file.
        self.answer_id: str | None = None
        self.answer_cost = 0.0
        # When the step now under way began: the model call, or whatever the model
        # did last. A step's time is what it took off the clock, waiting included,
        # so the times shown on a turn add up to the turn.
        self.step_started = time.monotonic()

    # --- The frame sequence --------------------------------------------------

    def run(self) -> Iterator[str]:
        """Every frame of the turn, from `meta` to `done`."""
        conversation_id = self.conversation.id

        try:
            # Inside the try, not in request scope, because this write can fail:
            # a message carrying attachments is far larger than a typed one, and
            # Firestore rejects a document over 1 MiB. Raising out here reaches
            # the user as an SSE error frame; raising in request scope was a 500
            # with no stream at all, which the browser could only report as
            # "Request failed (500)". The character budget in attachments.py is
            # what stops it happening; this is what makes it legible if it ever
            # does. See research/0023.
            conversations.add_message(
                conversation_id,
                "user",
                self.message,
                images=self.image_records,
                message_id=self.message_id,
            )
            self.live_version = live.start(conversation_id, self.conversation.project_id)
            self.live_at = datetime.now(UTC)
            self.last_checkpoint = time.monotonic()
            # `meta` comes after the live record exists, because it is how the
            # browser learns which conversation to stop: a Stop sent once it has
            # arrived always finds the turn. Sent before, a Stop pressed in the
            # first moments found nothing, fell back to closing the connection,
            # and on Cloud Run the turn ran to the end unseen (research/0044).
            yield sse(
                "meta",
                {
                    "conversation_id": conversation_id,
                    "name": self.conversation.name,
                    "is_new": self.is_new,
                    "message_id": self.message_id,
                },
            )
            if self._checks_citations:
                yield sse("citation_check", {"status": "pending", "citations": []})
            yield from self._loop()

        except GeneratorExit:
            # The browser disconnected - the user pressed stop or closed the
            # tab. Whatever was generated is real work that was paid for, so it
            # is persisted rather than thrown away. Re-raised so Flask can tear
            # the response down properly.
            #
            # Only reachable where the server hears about the disconnect: locally,
            # and not on Cloud Run, whose front end keeps the upstream open and
            # lets the turn run on (research/0044). Kept because the server it
            # runs on is not this code's decision.
            logger.info("Client disconnected during generation for %s", conversation_id)
            self.failed = True
            try:
                self._persist_and_finish()
            except Exception:
                logger.exception("Could not save disconnected turn %s", conversation_id)
            raise

        except Exception as error:
            # A provider failure is worth surfacing to the user rather than
            # leaving them watching a spinner forever.
            logger.exception("Generation failed for conversation %s", conversation_id)
            self.failed = True
            try:
                self._persist_and_finish()
            except Exception:
                logger.exception("Could not save failed turn %s", conversation_id)
                yield sse(
                    "error",
                    {
                        "message": (
                            "The turn failed and could not be saved. "
                            "Copy any answer shown before leaving this page."
                        )
                    },
                )
            else:
                yield sse("error", {"message": failure_message(error, self.model)})
            return

        try:
            cost = self._persist_and_finish()
        except Exception:
            logger.exception("Could not save completed turn %s", conversation_id)
            yield sse(
                "error",
                {
                    "message": (
                        "The answer could not be saved. "
                        "Copy it before leaving this page, then try again."
                    )
                },
            )
            return
        yield from self._check_frame()

        refreshed = User.get_by_id(self.user_id)
        yield sse(
            "done",
            {
                "cost": round(cost, 6),
                "total_cost": round(refreshed.estimated_cost, 4) if refreshed else 0,
                "usage_percentage": refreshed.usage_percentage if refreshed else 0,
                # A stopped turn ends the same way a finished one does, so the
                # browser can tell the two apart only by being told.
                "stopped": self.stopped,
                **self._answer_fields(),
                "context_tokens": estimate_tokens(self.context_chars),
            },
        )

    def _loop(self) -> Iterator[str]:
        """The tool loop: ask the model, run what it calls, until it answers."""
        for iteration in range(constants.MAX_TOOL_ITERATIONS + 1):
            # The last pass asks for an answer instead of another tool call.
            stop = _stop_reason(iteration, self.deadline, self._spent_so_far(), self.remaining_cap)
            if stop:
                logger.info(
                    "Ending the tool loop for %s after %d iteration(s): %s budget",
                    self.conversation.id,
                    iteration,
                    stop,
                )
                self.history.append(ChatMessage(role="user", content=FINAL_PASS_INSTRUCTIONS[stop]))

            calls, said = yield from self._ask_model()

            # Stopped mid-answer. What the model said so far is persisted like
            # any other ending; the provider's stream is closed when its
            # generator is dropped, and the tokens it did not get to report are
            # estimated by _persist, exactly as for a connection that died
            # (research/0019).
            if self.stopped:
                logger.info("Stopped the turn in %s at the user's request", self.conversation.id)
                return

            if not calls:
                # The model has finished. A follow-up typed while it was writing
                # that answer is caught here rather than stranded - this check is
                # the last one before the request ends, so unlike the one at the
                # tool boundary it is never throttled. A budget that has already
                # run out ends the turn regardless: the final-pass instruction has
                # been given and answered, and continuing would spend past a
                # limit the user set.
                if stop:
                    return
                self.last_queue_poll = time.monotonic()
                queued = conversations.take_queued(self.conversation.id, self.stream_started)
                if not queued:
                    return
                yield from self._inject(queued)
                continue

            # On the final pass any further tool calls are dropped rather than
            # run: there is no iteration left to feed the results to, so running
            # them would spend money on a result nobody reads and end the turn
            # with tool calls and no answer.
            if stop:
                logger.warning(
                    "Tool loop for %s ended on the %s budget; dropping %d unrun call(s)",
                    self.conversation.id,
                    stop,
                    len(calls),
                )
                return

            yield from self._run_tools(calls, said)
            if self.stopped:
                logger.info("Stopped the turn in %s before a tool call", self.conversation.id)
                return

            # "After the model uses a tool" is the point a follow-up can join the
            # turn without disturbing anything: the assistant turn that asked and
            # the results that answer it are both already in `history`, so a user
            # turn appended now is well-formed for every provider. Throttled,
            # because this is inside a loop that runs up to 200 times.
            if time.monotonic() - self.last_queue_poll >= constants.QUEUE_POLL_INTERVAL_SECONDS:
                self.last_queue_poll = time.monotonic()
                queued = conversations.take_queued(self.conversation.id, self.stream_started)
                if queued:
                    yield from self._inject(queued)

    def _ask_model(self) -> Iterator[str]:
        """
        Stream one completion to the browser. Returns the tool calls it asked
        for, and the text it said alongside them.

        Sets `stopped` if a checkpoint reports the turn was stopped mid-answer.
        """
        calls: list[ToolCall] = []
        said: list[str] = []
        # Reasoning the provider wants back with these calls (ReasoningItems);
        # kept on the assistant turn _run_tools writes into `history`.
        self.reasoning_items: tuple[dict, ...] = ()
        self.step_started = time.monotonic()

        for event in stream_completion(
            self.model,
            self.system_prompt,
            self.history,
            self.temperature,
            self.effort,
            self.tools,
        ):
            if isinstance(event, TextDelta | ToolCall):
                yield from self._close_thinking()
            if isinstance(event, TextDelta):
                _append_delta(self.segments, "text", event.text)
                said.append(event.text)
                yield sse("delta", {"text": event.text})
            elif isinstance(event, ThinkingDelta):
                _append_delta(self.segments, "thinking", event.text)
                yield sse("thinking", {"text": event.text})
            elif isinstance(event, ToolCall):
                calls.append(event)
            elif isinstance(event, ReasoningItems):
                self.reasoning_items = event.items
            elif isinstance(event, Usage):
                self.usage = _add_usage(self.banked, event)

            if not self._still_live():
                self.stopped = True
                break

        # Thinking cut off by a Stop, or with nothing after it.
        yield from self._close_thinking()
        self.banked = self.usage
        return calls, "".join(said)

    def _step_seconds(self) -> float:
        """What the step just finished took, starting the clock on the next."""
        now = time.monotonic()
        seconds = round(now - self.step_started, 1)
        self.step_started = now
        return seconds

    def _close_thinking(self) -> Iterator[str]:
        """Put its time on the thinking that has just ended, if any has."""
        last = self.segments[-1] if self.segments else None
        if last is None or last["type"] != "thinking" or "seconds" in last:
            return
        last["seconds"] = self._step_seconds()
        yield sse("thinking_done", {"seconds": last["seconds"]})

    def _run_tools(self, calls: list[ToolCall], said: str) -> Iterator[str]:
        """
        Run the calls one model pass asked for, and add them - with what the
        model `said` alongside them - and their results to `history`. Sets
        `stopped` if a Stop lands before one of them.
        """
        # Both roles go into the history the next iteration sends: the assistant
        # turn that asked, then the results that answer it. Providers reject a
        # tool result with no matching call, so these must stay paired and in
        # order.
        self.history.append(
            ChatMessage(
                role="assistant",
                content=said,
                tool_calls=tuple(calls),
                reasoning_items=self.reasoning_items,
            )
        )

        results = []
        for call in calls:
            # What the reader sees: a `use_skill_tool` envelope drawn as the
            # tool it carries, so a logged limitation is a row that says so. The
            # stored segment is display too, so the same unwrapped call goes
            # into it. `run_tool` gets the original.
            seen = shown(call)
            segment = {"type": "tool", "name": seen.name, "arguments": seen.arguments}
            self.segments.append(segment)
            yield sse("tool", {"name": seen.name, "arguments": seen.arguments})

            # Forced, for two reasons. A tool call can be the longest silent
            # stretch of a turn - thirty seconds for a picture, minutes for a
            # command - and somebody watching should see what it is waiting on.
            # And a Stop should land *before* a tool that spends money, not
            # after it. A call stopped here is stored without a result and draws
            # as interrupted, which is what it was.
            if not self._still_live(force=True):
                self.stopped = True
                return

            # The first code call of a conversation may wait on a cold start of
            # the sandbox service - scale-to-zero plus an image carrying polars.
            # Nothing else is on the wire while that happens, so without this
            # frame the UI shows a tool row that sits there. Emitted only once:
            # the second call in the same turn is warm and saying "starting"
            # again would be a lie.
            if call.name in SANDBOX_TOOL_NAMES and not self.environment_started:
                self.environment_started = True
                yield sse("tool_status", {"name": call.name, "status": "starting"})

            self.step_started = time.monotonic()
            result = run_tool(call, self.tool_context)
            results.append(result)

            # The model gets the whole result; the browser and Firestore get a
            # capped preview, so one 50,000-character fetch cannot bloat the
            # stream or the stored message.
            preview = result.content[: constants.TOOL_RESULT_PREVIEW_CHARS]
            segment["characters"] = len(result.content)
            segment["preview"] = preview
            # Display only: `to_context` sends none of these to the model.
            segment["seconds"] = self._step_seconds()
            if result.failed:
                segment["failed"] = True
            if seen.name in WEB_TOOL_NAMES:
                segment["sources"] = list(self.tool_context.sources)
            self.tool_context.sources.clear()
            yield sse(
                "tool_result",
                {k: v for k, v in segment.items() if k not in ("type", "arguments")},
            )

            # A file the model handed to the user, or a picture it made, becomes
            # a segment of its own, so it renders as a card in the timeline and
            # is still there when the conversation is reopened. The tool leaves
            # it on the context rather than in its returned string, because the
            # string is written for the model to read and parsing prose back out
            # of it would break the first time the wording changed. The frame is
            # named by the segment's type - `file` or `image` - and the browser
            # draws each its own way. See research/0025 and 0040.
            while self.tool_context.shared:
                shared = self.tool_context.shared.pop(0)
                self.segments.append(shared)
                yield sse(shared["type"], shared)

        self.history.append(ChatMessage(role="tool", content="", tool_results=tuple(results)))
        self.tool_message_indices.append(len(self.history) - 1)
        self.tool_output_chars = _trim_tool_output(
            self.history,
            self.tool_message_indices,
            self.tool_output_chars + sum(len(r.content) for r in results),
        )

    def _inject(self, entries: list[dict[str, str]]) -> Iterator[str]:
        """
        End the assistant's current message and open a new one after the user's
        queued follow-up.

        The follow-up cannot be appended into the message being written: the
        user's words have to be a `user` turn in the model's context and their
        own bubble in the timeline, and the stored `content` is what re-enters
        that context - mixing them into the assistant's reply would put the
        question inside the answer. So the turn splits, and the loop carries
        straight on with the same in-memory `history`, the same tools and the
        same budgets.

        The order of the two writes is load-bearing. Messages are ordered by
        `created_at`, so the assistant's message has to be stored *before* the
        user's or a reload shows the follow-up asked before the answer it
        followed. That is why the queue endpoint records the text and not the
        message.
        """
        self.spent += self._persist()
        yield from self._check_frame()
        for entry in entries:
            message_id = uuid4().hex
            conversations.add_message(
                self.conversation.id,
                "user",
                entry["text"],
                queue_id=entry["id"],
                message_id=message_id,
            )
            self.question_id = message_id
            self.history.append(ChatMessage(role="user", content=entry["text"]))
            self.context_chars += len(entry["text"])
            logger.info("Injected a queued message into the live turn for %s", self.conversation.id)
            # The answer to it has to sort after it, even if a Stop is noticed
            # before the next checkpoint confirms anything.
            self.live_at = datetime.now(UTC)
            yield sse(
                "queued",
                {
                    "message": entry["text"],
                    "id": entry["id"],
                    "message_id": message_id,
                    # The assistant message this split just closed.
                    **self._answer_fields(),
                },
            )

        self.segments = []
        self.tool_context.placed.clear()
        self.persistence_started = False
        if self._checks_citations:
            yield sse("citation_check", {"status": "pending", "citations": []})
        self.banked = Usage(prompt_tokens=0, completion_tokens=0)
        self.usage = self.banked
        # A browser watching this turn reloads when the count moves, which is how
        # it picks up the message just closed and the follow-up after it. Written
        # now rather than at the next interval, so the split shows as soon as it
        # happens. A Stop it reports is left for the next check to act on - it
        # will still be missing then.
        self.part += 1
        self._still_live(force=True)

    # --- State ---------------------------------------------------------------

    def _answer_fields(self) -> dict:
        """What the browser is told about the assistant message just stored."""
        return {
            "answer_id": self.answer_id,
            "model_id": self.model.id,
            "effort": self.effort,
            "answer_cost": round(self.answer_cost, 6),
        }

    @property
    def _checks_citations(self) -> bool:
        """The app's own check, or NZ law's; any other turn must not load a corpus."""
        return legal.checks_answers(self.tool_context.tool_groups)

    def _spent_so_far(self) -> float:
        """Everything this turn has cost: closed messages, the open one, its tools."""
        return self.spent + _cost_of(self.model, self.usage) + sum(self.tool_context.charges)

    def _still_live(self, force: bool = False) -> bool:
        """
        Write the answer so far for anyone watching, at most every
        LIVE_CHECKPOINT_INTERVAL_SECONDS unless forced, and say whether the turn
        should carry on.

        False means the live record is gone: the user pressed Stop, from this
        browser or another, or deleted the conversation. The same write is both
        the snapshot and the check - see data/live.py.
        """
        if not force and (
            time.monotonic() - self.last_checkpoint < constants.LIVE_CHECKPOINT_INTERVAL_SECONDS
        ):
            return True
        self.last_checkpoint = time.monotonic()
        segments = self.segments
        if self._checks_citations and not any(s["type"] == "citation_check" for s in segments):
            segments = [*segments, {"type": "citation_check", "status": "pending", "citations": []}]
        try:
            version = live.checkpoint(self.conversation.id, self.live_version, self.part, segments)
        except google_exceptions.GoogleAPICallError:
            # The live preview is expendable, the paid answer is not. Keep the
            # last confirmed version and retry the Stop check at the next boundary.
            logger.warning(
                "Live checkpoint failed for %s; continuing", self.conversation.id, exc_info=True
            )
            return True
        if version is None:
            return False
        self.live_version = version
        self.live_at = datetime.now(UTC)
        return True

    def _persist(self) -> float:
        """
        Store the assistant's message so far and bill it: the model's tokens and
        whatever its tools spent.

        The tool charges are drained here, on the message they belong to, so a
        turn split by a queued follow-up bills each image to the message that
        made it rather than all of them to the last.
        """
        charges = sum(self.tool_context.charges)
        self.persistence_started = True
        self.tool_context.charges.clear()
        # A stopped turn can hear the Stop long after it was pressed, and by then
        # the question it was answering may have been edited away - an edit cuts
        # the thread from that message (research/0054). Stored anyway, the
        # answer would land in the new thread, above the edited question.
        store = (
            not self.stopped
            or conversations.get_message(self.conversation.id, self.question_id) is not None
        )
        if store and self._checks_citations:
            message = {
                "role": "assistant",
                "content": _segment_text(self.segments, "text"),
                "segments": self.segments,
                "read_ids": sorted(self.tool_context.read_ids),
                "stopped": self.stopped or self.failed,
            }
            # A queued follow-up closes a complete message even though the
            # request continues; only cancellation/provider failure is partial.
            self.tool_context.legal_messages.append(message)
            check = legal.check_messages(self.conversation.id, self.tool_context.legal_messages)[-1]
            self.segments = legal.checked_segments(message, check)
        answer_id = uuid4().hex
        cost = _persist(
            self.conversation.id,
            self.user_id,
            self.model,
            self.segments,
            self.usage,
            charges,
            created_at=self.live_at if self.stopped else None,
            store=store,
            read_ids=sorted(self.tool_context.read_ids),
            stopped=self.stopped or self.failed,
            message_id=answer_id,
            effort=self.effort,
        )
        self.answer_cost = cost
        text = _segment_text(self.segments, "text")
        self.answer_id = answer_id if store and text.strip() else None
        # What the next turn will be sent of this message: its answer and, since
        # 0074, the tool work it replays - so the meter counts what is refused on.
        stored = {"role": "assistant", "content": text, "segments": self.segments}
        offered_now = offered(self.model, self.tools)
        self.context_chars += sum(
            message_chars(m) for m in conversations.to_context(stored, answer_id, offered_now)
        )
        return cost

    def _check_frame(self) -> Iterator[str]:
        """Show the same check segment that was persisted, before done or a split."""
        for segment in self.segments:
            if segment["type"] == "citation_check":
                yield sse("citation_check", segment)

    def _persist_and_finish(self) -> float:
        """
        Store the last message, then end the live record. Returns the turn's cost.

        `finish` comes after the store, never before: a browser watching this
        turn reloads the moment the record disappears, and has to find the answer
        there when it does. It is in a `finally` because a store that fails
        would otherwise leave the record behind, and a watching browser would
        spin until it went stale.
        """
        try:
            if self.persistence_started:
                raise RuntimeError(
                    "Message persistence was already attempted; refusing to bill twice"
                )
            return self.spent + self._persist()
        finally:
            # No version means the record was never written: the user's message
            # failed to store, and there is nothing to end.
            if self.live_version is not None:
                try:
                    live.finish(self.conversation.id, self.live_version)
                except google_exceptions.GoogleAPICallError:
                    logger.warning(
                        "Could not clear live record for %s", self.conversation.id, exc_info=True
                    )
