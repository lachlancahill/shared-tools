"""Model calls on a Claude plan (research/0024).

What must hold: the app's tool results reach the right call in the same process, a plan
that cannot take a call says so before anything is shown, the app's API key never pays by
accident, and no process outlives its turn. Claude Code is a scripted stand-in here; the
live check in the record is what proves the real one.
"""

import asyncio
import time

import pytest
from claude_agent_sdk import AssistantMessage, RateLimitEvent, RateLimitInfo, StreamEvent, TextBlock
from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge
from claude_plan import plan
from claude_plan.plan import PREFIX, Plan, PlanUnavailable, transcript

TOOLS = [
    {"name": "weather", "description": "Weather.", "input_schema": {"type": "object"}},
]


def _said(text: str) -> list[dict]:
    return [
        {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {}},
        {"type": "message_stop"},
    ]


def _called(*cities: str) -> list[dict]:
    events = [{"type": "message_start", "message": {"usage": {"input_tokens": 1}}}]
    for index, city in enumerate(cities):
        block = {"type": "tool_use", "id": f"call-{city}", "name": f"{PREFIX}weather"}
        delta = {"type": "input_json_delta", "partial_json": f'{{"city": "{city}"}}'}
        events += [
            {"type": "content_block_start", "index": index, "content_block": block},
            {"type": "content_block_delta", "index": index, "delta": delta},
        ]
    return [
        *events,
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {}},
        {"type": "message_stop"},
    ]


class _ClaudeCode:
    """Plays `script`: lists of events, SDK messages, or a callable given the tool handlers."""

    script: list = []
    live = 0
    started: list = []

    def __init__(self, options):
        self.options = options
        # Its own, so that a test can start the next one on another script.
        self.script = _ClaudeCode.script
        _ClaudeCode.started.append(self)

    async def __aenter__(self):
        _ClaudeCode.live += 1
        return self

    async def __aexit__(self, *_):
        _ClaudeCode.live -= 1

    async def query(self, prompt):
        self.asked = [message async for message in prompt]

    async def receive_messages(self):
        for step in self.script:
            if isinstance(step, list):
                for event in step:
                    yield StreamEvent(uuid="u", session_id="s", event=event)
            elif callable(step):
                await step()
            else:
                yield step
        await asyncio.sleep(60)


@pytest.fixture
def claude(monkeypatch):
    handlers = {}
    monkeypatch.setattr(plan, "ClaudeSDKClient", _ClaudeCode)
    monkeypatch.setattr(
        plan,
        "create_sdk_mcp_server",
        lambda name, tools: handlers.update({t.name: t.handler for t in tools}),
    )
    _ClaudeCode.live = 0
    _ClaudeCode.started = []
    _ClaudeCode.handlers = handlers
    return _ClaudeCode


async def _listed_tools(server) -> list[dict]:
    """The tools as Claude Code is told of them, over the SDK's own bridge."""
    bridge = SdkMcpBridge("app", server)
    start = {"protocolVersion": "2025-06-18", "capabilities": {}}
    start["clientInfo"] = {"name": "test", "version": "1"}
    await bridge.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": start})
    await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    answer = await bridge.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    await bridge.aclose()
    return answer["result"]["tools"]


def _request(messages=None, model="claude-opus-5-6") -> dict:
    return {
        "model": model,
        "system": "s",
        "messages": messages or [{"role": "user", "content": "Hi"}],
        "tools": TOOLS,
        "max_tokens": 1000,
        "effort": "low",
    }


def _results(**by_city: str) -> list[dict]:
    calls = [
        {"type": "tool_use", "id": f"call-{c}", "name": "weather", "input": {}} for c in by_city
    ]
    results = [
        {"type": "tool_result", "tool_use_id": f"call-{c}", "content": text}
        for c, text in by_city.items()
    ]
    return [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": calls},
        {"role": "user", "content": results},
    ]


def _settles(live: int) -> bool:
    """Whether the number of processes comes to this, given a moment."""
    deadline = time.monotonic() + 2
    while _ClaudeCode.live != live and time.monotonic() < deadline:
        time.sleep(0.01)
    return _ClaudeCode.live == live


def _limit(resets_at: float) -> list:
    info = RateLimitInfo(status="rejected", resets_at=int(resets_at))
    words = [TextBlock(text="You've hit your limit")]
    return [
        RateLimitEvent(rate_limit_info=info, uuid="u", session_id="s"),
        AssistantMessage(content=words, model="m", error="rate_limit"),
    ]


def test_each_result_reaches_its_own_call_and_the_same_process_answers(claude):
    collected = {}

    async def collect():
        # Asked for in the other order: results are matched by arguments, not position.
        for city in ("Quito", "Lima"):
            result = await claude.handlers["weather"]({"city": city})
            collected[city] = result["content"][0]["text"]

    claude.script = [_called("Lima", "Quito"), collect, _said("Done")]
    access = Plan("token")

    first = list(access.open(_request()))
    names = [e["content_block"]["name"] for e in first if e["type"] == "content_block_start"]
    assert names == ["weather", "weather"]
    assert claude.live == 1

    second = list(access.open(_request(_results(Lima="fog", Quito="rain"))))
    assert second[1]["delta"]["text"] == "Done"
    assert collected == {"Lima": "fog", "Quito": "rain"}
    assert _settles(0)


def test_a_limit_sends_that_model_to_the_key_until_it_resets(claude):
    resets_at = int(time.time()) + 3600
    claude.script = _limit(resets_at)
    access = Plan("token")
    with pytest.raises(PlanUnavailable, match="usage limit") as first:
        access.open(_request())
    assert (first.value.refusal.kind, first.value.refusal.until) == ("limit", resets_at)

    claude.script = [_said("Hello")]
    with pytest.raises(PlanUnavailable, match="resting") as second:
        access.open(_request())
    assert second.value.refusal == first.value.refusal
    assert list(access.open(_request(model="claude-sonnet-5-5")))
    assert _settles(0)


def test_a_failure_after_the_first_words_is_not_hidden(claude):
    """The key would answer again from the start, under words already on the page."""
    claude.script = [_said("Half")[:2], *_limit(time.time() + 3600)]
    stream = Plan("token").open(_request())
    with pytest.raises(RuntimeError, match="usage limit"):
        list(stream)
    assert _settles(0)


def test_a_turn_stopped_while_a_tool_runs_leaves_no_process(claude):
    claude.script = [_called("Lima")]
    access = Plan("token")
    list(access.open(_request(), turn="mine"))
    list(access.open(_request(), turn="another"))
    assert claude.live == 2

    access.finish("mine")

    assert _settles(1)
    with pytest.raises(PlanUnavailable, match="no session"):
        access.open(_request(_results(Lima="fog")), turn="mine")


# --- A proxy, which names no turns ------------------------------------------------


def test_one_chats_question_leaves_anothers_tools_waiting(claude):
    """A proxy's threads are a pool, so two chats' requests may share one."""
    collected = []

    async def collect():
        collected.append(await claude.handlers["weather"]({"city": "Lima"}))

    claude.script = [_called("Lima"), collect, _said("Done")]
    access = Plan("token")
    list(access.open(_request()))
    claude.script = [_said("Hello")]
    list(access.open(_request([{"role": "user", "content": "Another chat"}])))

    answer = list(access.open(_request(_results(Lima="fog"))))

    assert answer[1]["delta"]["text"] == "Done"
    assert collected[0]["content"][0]["text"] == "fog"


@pytest.mark.parametrize(
    ("beside", "asked"),
    [([], plan.CARRY_ON), ([{"type": "text", "text": "Stop, just Lima"}], None)],
)
def test_results_no_process_can_take_start_again_from_the_history(claude, beside, asked):
    """In the question itself Claude Code drops them, and the model calls the tool again."""
    claude.script = [_said("Fog in Lima")]
    messages = _results(Lima="fog")
    results = list(messages[-1]["content"])
    messages[-1]["content"] = results + beside

    assert list(Plan("token").open(_request(messages)))

    started = claude.started[-1]
    history = [entry["message"]["content"] for entry in started.options.session_store._entries]
    assert history[-1] == results
    assert started.asked[0]["message"]["content"] == (asked or beside)


def test_a_shortened_history_is_not_answered_from_the_long_one(claude):
    claude.script = [_called("Lima")]
    access = Plan("token")
    earlier = [{"role": "user", "content": "Old"}, {"role": "assistant", "content": "Older"}]
    list(access.open(_request([*earlier, {"role": "user", "content": "Hi"}])))

    claude.script = [_said("From the summary")]
    answer = list(access.open(_request(_results(Lima="fog"))))

    assert answer[1]["delta"]["text"] == "From the summary"


def test_a_waiting_process_gives_up_its_place_but_an_answering_one_does_not(claude):
    claude.script = [_called("Lima")]
    access = Plan("token")
    for _ in range(plan.MAX_SESSIONS + 1):
        list(access.open(_request()))
    assert _settles(plan.MAX_SESSIONS)

    claude.script = [_said("Half")]
    answering = [access.open(_request()) for _ in range(plan.MAX_SESSIONS)]
    with pytest.raises(PlanUnavailable, match="too many"):
        access.open(_request())
    for stream in answering:
        list(stream)
    assert _settles(0)


def test_an_abandoned_process_closes_by_itself(claude, monkeypatch):
    monkeypatch.setattr(plan, "UNOWNED_WAIT_SECONDS", 0.05)
    claude.script = [_called("Lima")]
    list(Plan("token").open(_request()))
    assert _settles(0)


# --- What Claude Code is given ----------------------------------------------------


def test_a_long_tool_result_is_not_cut_to_a_preview():
    """Over 50,000 characters, Claude Code shows the model 2 kB unless the tool says otherwise."""
    server = plan._Session(_request(), "token", None, 1)._server()["instance"]
    (listed,) = asyncio.run(_listed_tools(server))
    assert listed["_meta"]["anthropic/maxResultSizeChars"] == plan.MAX_RESULT_CHARS


def test_the_apps_own_api_key_is_withheld_from_claude_code(claude, tmp_path):
    """Claude Code prefers a key to the plan, and would bill it without saying so."""
    environment = plan._Session(_request(), "token", None, 1)._environment(tmp_path)
    assert environment["CLAUDE_CODE_OAUTH_TOKEN"] == "token"
    assert environment["ANTHROPIC_API_KEY"] == environment["ANTHROPIC_AUTH_TOKEN"] == ""


def test_a_transcript_is_one_chain_under_claude_codes_tool_names():
    thinking = {"type": "thinking", "thinking": "hm", "signature": "for the key's account"}
    messages = _results(Lima="fog")
    messages[1]["content"].insert(0, thinking)

    entries = transcript(messages, "session", "claude-opus-5-6")

    assert [e["parentUuid"] for e in entries] == [None, entries[0]["uuid"], entries[1]["uuid"]]
    (call,) = entries[1]["message"]["content"]
    assert call["name"] == f"{PREFIX}weather"
    assert entries[2]["message"]["content"][0]["tool_use_id"] == call["id"]
