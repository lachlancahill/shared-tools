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

    def __init__(self, options):
        self.options = options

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


def _all_closed() -> bool:
    deadline = time.monotonic() + 2
    while _ClaudeCode.live and time.monotonic() < deadline:
        time.sleep(0.01)
    return _ClaudeCode.live == 0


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
    assert _all_closed()


def test_a_limit_sends_that_model_to_the_key_until_it_resets(claude):
    claude.script = _limit(time.time() + 3600)
    access = Plan("token")
    with pytest.raises(PlanUnavailable, match="usage limit"):
        access.open(_request())

    claude.script = [_said("Hello")]
    with pytest.raises(PlanUnavailable, match="resting"):
        access.open(_request())
    assert list(access.open(_request(model="claude-sonnet-5-5")))
    assert _all_closed()


def test_a_failure_after_the_first_words_is_not_hidden(claude):
    """The key would answer again from the start, under words already on the page."""
    claude.script = [_said("Half")[:2], *_limit(time.time() + 3600)]
    stream = Plan("token").open(_request())
    with pytest.raises(RuntimeError, match="usage limit"):
        list(stream)
    assert _all_closed()


def test_a_turn_stopped_while_a_tool_runs_leaves_no_process(claude):
    claude.script = [_called("Lima")]
    access = Plan("token")
    list(access.open(_request()))
    assert claude.live == 1

    access.finish()

    assert _all_closed()
    with pytest.raises(PlanUnavailable, match="no session"):
        access.open(_request(_results(Lima="fog")))


def test_a_long_tool_result_is_not_cut_to_a_preview():
    """Over 50,000 characters, Claude Code shows the model 2 kB unless the tool says otherwise."""
    server = plan._Session(_request(), "token")._server()["instance"]
    (listed,) = asyncio.run(_listed_tools(server))
    assert listed["_meta"]["anthropic/maxResultSizeChars"] == plan.MAX_RESULT_CHARS


def test_the_apps_own_api_key_is_withheld_from_claude_code(claude, tmp_path):
    """Claude Code prefers a key to the plan, and would bill it without saying so."""
    environment = plan._Session(_request(), "token")._environment(tmp_path)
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
