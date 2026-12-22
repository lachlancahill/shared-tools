"""
Model calls on a Claude plan, for an app that runs its own tools (research/0024).

The calls go through Anthropic's Agent SDK, which runs the unmodified Claude Code binary
signed in with a `claude setup-token` token. **The token is only ever given to that
binary.** Sending it to the Messages API ourselves is what Anthropic blocks accounts for.

Claude Code wants to own the conversation and the tool loop, and the app already owns
both. `Plan.open` hides the difference: it takes one Messages-shaped request and returns
that one response's stream events, as the API would.

* **History** is written as a Claude Code transcript and resumed.
* **Tools** are declared to Claude Code as an MCP server whose handlers only wait. When the
  model calls some, the response ends and the process stays up. The next request carries
  the results, the handlers return them, and the model carries on. One process per turn
  keeps the prompt cache; starting afresh for each call re-sent the whole tool history.
* **Turns** are named by an app that runs them. A proxy only sees requests, so it names none,
  and its waiting processes are no more than a cache (research/0025).
* None of Claude Code's own tools, settings or memory are loaded.
"""

import asyncio
import json
import logging
import queue
import shutil
import tempfile
import threading
import time
from collections.abc import Hashable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    RateLimitEvent,
    ResultMessage,
    StreamEvent,
    ToolAnnotations,
    create_sdk_mcp_server,
    tool,
)

logger = logging.getLogger(__name__)

# How Claude Code names an MCP server's tools. Added to what it is sent and taken off
# what comes back, so the app only sees its own names.
SERVER = "app"
PREFIX = f"mcp__{SERVER}__"

# Each open turn is a process of about 140 MB. Past this many the key takes the call.
MAX_SESSIONS = 4
# How long a model may go without a word before the call is given up.
SILENCE_SECONDS = 300
# How long to leave a model alone after a refusal that does not say when it ends.
REST_SECONDS = 600
# Claude Code writes a longer tool result to a file and shows the model a preview.
MAX_RESULT_CHARS = 500_000
# The longest an app's tool may run, in milliseconds.
TOOL_TIMEOUT_MS = 1_800_000
# How long a process nobody's turn owns may wait for tool results. Most tools take seconds;
# after this the next request starts again from its history, which costs a cold prompt cache.
UNOWNED_WAIT_SECONDS = 900
# What to ask when a history ends in tool results and no process is waiting for them. Claude
# Code only starts from a question.
CARRY_ON = "Continue."
# Claude Code's words for trouble at Anthropic's end.
OVERLOADED = {"server_error", "overloaded"}


@dataclass(frozen=True)
class Refusal:
    """The plan said no, and what kind of no, for an app that tells somebody (research/0025)."""

    # "limit": the allowance is used up. "overloaded": Anthropic's servers are struggling.
    # "problem": anything else, which may need a person, such as a token that has lapsed.
    kind: str
    detail: str
    until: float  # Unix time the plan is worth asking again


class PlanUnavailable(Exception):
    """
    The plan could not take this call, and nothing has been shown: use the API key.

    `refusal` is None when the plan was never asked: too many turns at once, or a turn that
    has already moved to the key.
    """

    def __init__(self, reason: str, refusal: Refusal | None = None):
        super().__init__(reason)
        self.refusal = refusal


class _Failure:
    """What a session puts on its queue when Claude Code reports an error or dies."""

    def __init__(self, kind: str, text: str):
        self.kind, self.text = kind, text


class Plan:
    """One process's use of the plan. Make one and keep it."""

    def __init__(self, token: str):
        self._token = token
        self._lock = threading.Lock()
        self._sessions: set[_Session] = set()
        # Model to the refusal it is resting after. By model because some limits are.
        self._resting: dict[str, Refusal] = {}
        # The Agent SDK is async and the apps are not, so its sessions share one loop.
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="claude-plan", daemon=True).start()

    def open(self, request: dict, turn: Hashable | None = None) -> Iterator[dict]:
        """
        One response's raw stream events, `message_start` to `message_stop`.

        `request` has `model`, `system`, `messages`, `tools`, `max_tokens` and `effort`
        ("" for the model's own), with messages and tools in the Messages API's shape.

        `turn` names the app's turn. A new question then closes whatever that turn left open,
        and tool results with no process waiting for them are PlanUnavailable, because the
        turn has moved to the API key. Call `finish` with the same name when the turn ends.

        Without one (a proxy, which cannot tell whose request this is) a new question closes
        nothing. A process waiting for results closes after UNOWNED_WAIT_SECONDS, or when its
        place is needed, and results that find none start a new one from the history.

        Raises PlanUnavailable for any failure before the first words. A later one is a
        RuntimeError from the iterator, because the reader has already seen part of it.
        """
        model = request["model"]
        resting = self._resting.get(model)
        if resting is not None and time.time() < resting.until:
            raise PlanUnavailable(f"{model} is resting", resting)

        session = self._session_for(request, turn)
        events = session.response()
        opening = []
        try:
            for event in events:
                opening.append(event)
                if event["type"] == "content_block_delta":
                    break
        except _SessionError as error:
            self._drop(session)
            raise PlanUnavailable(str(error), self._refused(model, session, error)) from error
        return self._rest_of(session, opening, events)

    def finish(self, turn: Hashable) -> None:
        """
        End whatever this turn still has open. Call it when a turn ends.

        By name, because a turn can be stopped before it has recorded the calls a session is
        waiting on, so looking a session up by its calls would miss that one and leave its
        process running.
        """
        with self._lock:
            mine = [s for s in self._sessions if s.turn == turn]
        for session in mine:
            self._drop(session)

    def _session_for(self, request: dict, turn: Hashable | None) -> "_Session":
        """The live session these tool results answer, or a new one for a new question."""
        last = request["messages"][-1]
        results = _blocks([last], "tool_result")
        # Words beside the results are a follow-up, which a waiting process cannot be told.
        if results and len(results) == len(last["content"]):
            session = self._claim(request, {r["tool_use_id"] for r in results}, turn)
            if session is not None:
                session.answer(results)
                return session
            if turn is not None:
                # The turn began on the key, or moved to it. It stays there.
                raise PlanUnavailable("no session is waiting for these tool results")

        if turn is not None:
            # A follow-up typed mid-turn is a new question over a longer history.
            self.finish(turn)
        session = _Session(_as_question(request), self._token, turn, len(request["messages"]))
        evicted = None
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                evicted = self._longest_unowned_wait()
                if evicted is None:
                    raise PlanUnavailable("too many turns are on the plan already")
                self._sessions.discard(evicted)
            self._sessions.add(session)
        if evicted is not None:
            evicted.close()
        session.start(self._loop)
        return session

    def _claim(self, request: dict, ids: set[str], turn: Hashable | None) -> "_Session | None":
        """
        The session waiting for exactly these results, no longer counted as waiting.

        An unowned one must also have seen the rest of this history: a caller that has shortened
        it since (compaction) would otherwise be answered from the long version.
        """
        length = len(request["messages"])
        with self._lock:
            for session in self._sessions:
                same_history = turn is not None or session.length + 2 == length
                if session.pending == ids and session.turn == turn and same_history:
                    session.length = length
                    session.waiting_since = None
                    return session
        return None

    def _longest_unowned_wait(self) -> "_Session | None":
        """Whose place may be taken. Called with the lock held."""
        waiting = [s for s in self._sessions if s.turn is None and s.waiting_since is not None]
        return min(waiting, key=lambda s: s.waiting_since, default=None)

    def _wait_for_results(self, session: "_Session") -> None:
        """Keep a session while its tools run; an unowned one only for so long."""
        since = time.monotonic()
        with self._lock:
            session.waiting_since = since
        if session.turn is None:
            self._loop.call_soon_threadsafe(
                self._loop.call_later, UNOWNED_WAIT_SECONDS, self._expire, session, since
            )

    def _expire(self, session: "_Session", since: float) -> None:
        with self._lock:
            if session not in self._sessions or session.waiting_since != since:
                return
            self._sessions.discard(session)
        session.close()

    def _rest_of(self, session: "_Session", opening: list[dict], events) -> Iterator[dict]:
        try:
            yield from opening
            yield from events
        except _SessionError as error:
            raise RuntimeError(f"Claude plan stream failed: {error}") from error
        finally:
            # Kept only while tools run. A Stop closes this generator part-way, and the
            # process has to go with it.
            if session.pending:
                self._wait_for_results(session)
            else:
                self._drop(session)

    def _drop(self, session: "_Session") -> None:
        with self._lock:
            self._sessions.discard(session)
        session.close()

    def _refused(self, model: str, session: "_Session", error: "_SessionError") -> Refusal:
        """What went wrong, resting the model if asking again soon would only repeat it."""
        now = time.time()
        if error.kind == "rate_limit":
            refusal = Refusal("limit", str(error), session.resets_at or now + REST_SECONDS)
            logger.info("Claude plan limit reached for %s; using the API key", model)
        elif error.kind == "authentication_failed":
            refusal = Refusal("problem", str(error), now + REST_SECONDS)
            logger.error("The Claude plan token was refused; make a new one (research/0024)")
        else:
            # About this call, as far as anyone knows, so the next one may ask.
            kind = "overloaded" if error.kind in OVERLOADED else "problem"
            logger.warning("Claude plan could not take a call to %s: %s", model, error)
            return Refusal(kind, str(error), now)
        self._resting[model] = refusal
        return refusal


class _SessionError(Exception):
    def __init__(self, kind: str, text: str):
        super().__init__(f"{kind}: {text}")
        self.kind = kind


class _Session:
    """One Claude Code process, for one turn."""

    def __init__(self, request: dict, token: str, turn: Hashable | None, length: int):
        self.turn = turn
        # How many messages the caller's history had at its last request.
        self.length = length
        self.pending: set[str] = set()
        self.waiting_since: float | None = None
        self.resets_at: float | None = None
        self._request = request
        self._token = token
        self._events: queue.Queue[dict | _Failure] = queue.Queue()
        # Tool results not yet collected by a handler.
        self._answers: list[dict] = []
        self._answered = asyncio.Condition()
        # Name and arguments of each pending call, to match a handler to its result.
        self._calls: dict[str, tuple[str, dict]] = {}

    # --- Called from the app's thread -----------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._run_future = asyncio.run_coroutine_threadsafe(self._run(), loop)

    def close(self) -> None:
        self._run_future.cancel()

    def answer(self, results: list[dict]) -> None:
        """Hand the waiting handlers their results."""
        calls = [(*self._calls[r["tool_use_id"]], r["content"]) for r in results]
        self.pending = set()
        self._calls = {}
        asyncio.run_coroutine_threadsafe(self._deliver(calls), self._loop)

    def response(self) -> Iterator[dict]:
        """The next response's events. Leaves `pending` set if it ended in tool calls."""
        arguments: dict[int, list[str]] = {}
        named: dict[int, tuple[str, str]] = {}
        while True:
            try:
                event = self._events.get(timeout=SILENCE_SECONDS)
            except queue.Empty:
                raise _SessionError("timeout", f"silent for {SILENCE_SECONDS}s") from None
            if isinstance(event, _Failure):
                raise _SessionError(event.kind, event.text)

            if event["type"] == "content_block_start":
                block = event["content_block"]
                if block["type"] == "tool_use":
                    name = block["name"].removeprefix(PREFIX)
                    event = {**event, "content_block": {**block, "name": name}}
                    named[event["index"]] = (block["id"], name)
                    arguments[event["index"]] = []
            elif event["type"] == "content_block_delta":
                if event["delta"]["type"] == "input_json_delta":
                    arguments[event["index"]].append(event["delta"]["partial_json"])
            elif event["type"] == "message_delta" and event["delta"]["stop_reason"] == "tool_use":
                self._calls = {
                    call_id: (name, json.loads("".join(arguments[index]) or "{}"))
                    for index, (call_id, name) in named.items()
                }
                self.pending = set(self._calls)
            yield event
            if event["type"] == "message_stop":
                return

    # --- On the event loop ----------------------------------------------------

    async def _run(self) -> None:
        # Everything Claude Code writes, the conversation included, goes with the turn.
        home = Path(tempfile.mkdtemp(prefix="claude-plan-"))
        try:
            async with ClaudeSDKClient(self._options(home)) as client:
                await client.query(self._question())
                async for message in client.receive_messages():
                    self._take(message)
            self._events.put(_Failure("ended", "Claude Code exited"))
        except Exception as error:
            # The app's thread is waiting on the queue, so it has to hear of this there.
            logger.warning("Claude Code failed", exc_info=True)
            self._events.put(_Failure("process", str(error)))
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def _take(self, message) -> None:
        if isinstance(message, StreamEvent):
            self._events.put(message.event)
        elif isinstance(message, RateLimitEvent):
            if message.rate_limit_info.status == "rejected":
                self.resets_at = message.rate_limit_info.resets_at
        elif isinstance(message, AssistantMessage) and message.error:
            text = "".join(getattr(block, "text", "") for block in message.content)
            # "usage limit" is the wording the apps look for to say "try another model".
            limit = "usage limit: " if message.error == "rate_limit" else ""
            self._events.put(_Failure(message.error, limit + text))
        elif isinstance(message, ResultMessage) and message.is_error:
            self._events.put(_Failure("result", str(message.result)))

    async def _question(self):
        content = self._request["messages"][-1]["content"]
        yield {
            "type": "user",
            "message": {"role": "user", "content": content},
            "parent_tool_use_id": None,
        }

    def _options(self, home: Path) -> ClaudeAgentOptions:
        request = self._request
        # A file, because a long prompt is over Linux's limit for one argument.
        system = home / "system.txt"
        system.write_text(request["system"])
        options = ClaudeAgentOptions(
            tools=[],
            setting_sources=[],
            strict_mcp_config=True,
            system_prompt={"type": "file", "path": str(system)},
            model=request["model"],
            effort=request["effort"] or None,
            thinking={"type": "adaptive", "display": "summarized"},
            include_partial_messages=True,
            cwd=home,
            env=self._environment(home),
        )
        if request["tools"]:
            options.mcp_servers = {SERVER: self._server()}
            options.allowed_tools = [PREFIX + t["name"] for t in request["tools"]]
        history = request["messages"][:-1]
        if history:
            options.resume = str(uuid4())
            options.session_store = _History(transcript(history, options.resume, request["model"]))
        return options

    def _environment(self, home: Path) -> dict[str, str]:
        return {
            "CLAUDE_CODE_OAUTH_TOKEN": self._token,
            # Claude Code prefers an API key to the plan, and the app's own is inherited.
            "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_AUTH_TOKEN": "",
            "CLAUDE_CONFIG_DIR": str(home / "config"),
            # Falling back to the key is quicker than trying again here.
            "CLAUDE_CODE_MAX_RETRIES": "0",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(self._request["max_tokens"]),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            # The app decides what is in the context.
            "DISABLE_AUTO_COMPACT": "1",
            "ENABLE_TOOL_SEARCH": "false",
            "MCP_TOOL_TIMEOUT": str(TOOL_TIMEOUT_MS),
            "MAX_MCP_OUTPUT_TOKENS": str(MAX_RESULT_CHARS),
        }

    def _server(self):
        # Read-only lets Claude Code collect parallel calls' results together. What a tool
        # really does has already happened, in the app.
        hints = ToolAnnotations(readOnlyHint=True, maxResultSizeChars=MAX_RESULT_CHARS)
        return create_sdk_mcp_server(
            SERVER,
            tools=[
                tool(t["name"], t["description"], t["input_schema"], hints)(
                    self._handler(t["name"])
                )
                for t in self._request["tools"]
            ],
        )

    def _handler(self, name: str):
        async def wait_for_result(arguments: dict) -> dict:
            async with self._answered:
                await self._answered.wait_for(lambda: any(a[0] == name for a in self._answers))
                same_name = [a for a in self._answers if a[0] == name]
                answer = next((a for a in same_name if a[1] == arguments), same_name[0])
                self._answers.remove(answer)
            return {"content": _mcp_content(answer[2])}

        return wait_for_result

    async def _deliver(self, answers: list[tuple[str, dict, str | list]]) -> None:
        async with self._answered:
            # Replaced, not added to: a call Claude Code rejected itself never collects its
            # result, and that must not go to a later call.
            self._answers = answers
            self._answered.notify_all()


class _History:
    """The Agent SDK's session store, holding the one transcript to resume."""

    def __init__(self, entries: list[dict]):
        self._entries = entries

    async def load(self, key) -> list[dict] | None:
        return None if key.get("subpath") else self._entries

    async def append(self, key, entries) -> None:
        """The app stores the conversation itself."""


def transcript(messages: list[dict], session_id: str, model: str) -> list[dict]:
    """
    Messages-API history as the entries Claude Code resumes from.

    The entry format is Claude Code's own and not documented; it is what the pinned SDK's
    binary writes. `tests/test_claude_plan.py` holds the shape, and the live check in
    research/0024 is what shows a new version still reads it.
    """
    entries: list[dict] = []
    for message in messages:
        entry_id = str(uuid4())
        content = message["content"]
        if message["role"] == "assistant":
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
            # Thinking signed for the key's account is no use to the plan's.
            blocks = [
                {**b, "name": PREFIX + b["name"]} if b["type"] == "tool_use" else b
                for b in blocks
                if b["type"] not in ("thinking", "redacted_thinking")
            ]
            calls = any(b["type"] == "tool_use" for b in blocks)
            body = {
                "id": f"msg_{entry_id}",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": blocks,
                "stop_reason": "tool_use" if calls else "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        else:
            body = {"role": "user", "content": content}
        entries.append(
            {
                "type": message["role"],
                "uuid": entry_id,
                "parentUuid": entries[-1]["uuid"] if entries else None,
                "sessionId": session_id,
                "isSidechain": False,
                "userType": "external",
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "message": body,
            }
        )
    return entries


def _as_question(request: dict) -> dict:
    """
    The request with any tool results in its last message moved into the history.

    Asked with results in the question itself, Claude Code does not see them, and the model
    calls the tool again (research/0025).
    """
    *history, last = request["messages"]
    results = _blocks([last], "tool_result")
    if not results:
        return request
    words = [block for block in last["content"] if block["type"] != "tool_result"]
    question = {"role": "user", "content": words or CARRY_ON}
    return {**request, "messages": [*history, {"role": "user", "content": results}, question]}


def _blocks(messages: list[dict], kind: str) -> list[dict]:
    return [
        block
        for message in messages
        if isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == kind
    ]


def _mcp_content(content: str | list[dict]) -> list[dict]:
    """A `tool_result`'s content in MCP's shape, which spells images differently."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [
        {
            "type": "image",
            "data": block["source"]["data"],
            "mimeType": block["source"]["media_type"],
        }
        if block["type"] == "image"
        else block
        for block in content
    ]
