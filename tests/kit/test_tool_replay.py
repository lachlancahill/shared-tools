"""
A past turn's tool work is replayed into the next one (research/0074, R2).

Before, only `content` re-entered the context, so every follow-up started without
the facts the last turn read or the draft it wrote. What is pinned: the replay has
the loop's own native shape, in the order it happened, with ids that are the same
on every turn (or the prefix cache misses); a call is sent only under a name the
request carries (or the provider 400s); and the context check counts it all.
"""

from chat_kit import constants
from chat_kit.data.conversations import to_context
from chat_kit.llm import anthropic_client, openai_responses_client
from chat_kit.llm.base import ChatMessage
from chat_kit.llm.models import get_model
from chat_kit.tools import tools_for
from chat_kit.turn import context_room, fits_context, message_chars, offered

CODE = frozenset(spec.name for spec in tools_for(True))

ANSWER = {
    "role": "assistant",
    "content": "Reading the statement.\n\nHere is the draft.",
    "segments": [
        {"type": "thinking", "text": "Plan it."},
        {"type": "text", "text": "Reading the statement."},
        {
            "type": "tool",
            "name": "read_file",
            "arguments": {"path": "uploads/statement.txt"},
            "characters": 5_000,
            "preview": "She saw the car at 9.",
        },
        {
            "type": "tool",
            "name": "write_file",
            "arguments": {"path": "outputs/draft.md", "content": "Members of the jury..."},
            "characters": 12,
            "preview": "Wrote 1 file",
        },
        {"type": "file", "name": "draft.md", "path": "outputs/draft.md"},
        {"type": "text", "text": "Here is the draft."},
    ],
}


def test_a_turn_replays_as_calls_then_results_then_the_answer():
    turns = to_context(ANSWER, "m1", CODE)

    assert [(t.role, t.content) for t in turns] == [
        ("assistant", "Reading the statement."),
        ("tool", ""),
        ("assistant", "Here is the draft."),
    ]
    calls, results = turns[0].tool_calls, turns[1].tool_results
    assert [(c.id, c.name) for c in calls] == [
        ("hist-m1-0", "read_file"),
        ("hist-m1-1", "write_file"),
    ]
    assert calls[1].arguments["content"] == "Members of the jury..."
    assert [r.call_id for r in results] == ["hist-m1-0", "hist-m1-1"]
    # A cut preview says so; a whole one is just the result.
    assert results[0].content.startswith("She saw the car at 9.")
    assert "the first 21 of 5,000 characters" in results[0].content
    assert results[1].content == "Wrote 1 file"


def test_the_replay_is_the_same_bytes_every_turn():
    assert to_context(ANSWER, "m1", CODE) == to_context(ANSWER, "m1", CODE)


def test_text_between_calls_goes_with_the_call_it_preceded():
    segments = [
        {"type": "text", "text": "First I list."},
        {"type": "tool", "name": "list_files", "arguments": {}, "characters": 2, "preview": "ok"},
        {"type": "text", "text": "Now I read."},
        {
            "type": "tool",
            "name": "read_file",
            "arguments": {"path": "a"},
            "characters": 1,
            "preview": "x",
        },
        {"type": "text", "text": "Done."},
    ]
    turns = to_context({"role": "assistant", "content": "", "segments": segments}, "m2", CODE)

    assert [(t.role, t.content, [c.name for c in t.tool_calls]) for t in turns] == [
        ("assistant", "First I list.", ["list_files"]),
        ("tool", "", []),
        ("assistant", "Now I read.", ["read_file"]),
        ("tool", "", []),
        ("assistant", "Done.", []),
    ]


def test_a_message_without_tool_calls_is_unchanged():
    plain = {
        "role": "assistant",
        "content": "Just words.",
        "segments": [{"type": "text", "text": "Just words."}],
    }
    old = {"role": "assistant", "content": "From before segments."}

    assert to_context(plain, "a", CODE) == [ChatMessage(role="assistant", content="Just words.")]
    assert to_context(old, "b", CODE) == [
        ChatMessage(role="assistant", content="From before segments.")
    ]
    # Nothing offered - a model without tools - is the old content, calls and all.
    assert to_context(ANSWER, "m1", frozenset()) == [
        ChatMessage(role="assistant", content=ANSWER["content"])
    ]


def test_a_deferred_tool_is_sent_inside_use_skill_tool_and_an_unoffered_one_not_at_all():
    segments = [
        {
            "type": "tool",
            "name": "read_pdf",
            "arguments": {"path": "x.pdf"},
            "characters": 1,
            "preview": "p",
        },
        {
            "type": "tool",
            "name": "run_command",
            "arguments": {"command": "ls"},
            "characters": 1,
            "preview": "l",
        },
        {"type": "text", "text": "Read it."},
    ]
    message = {"role": "assistant", "content": "Read it.", "segments": segments}

    without_code = frozenset(spec.name for spec in tools_for(False))
    (asked, answered, answer) = to_context(message, "m3", without_code)
    (call,) = asked.tool_calls
    assert call.name == "use_skill_tool"
    assert call.arguments == {"name": "read_pdf", "arguments": {"path": "x.pdf"}}
    assert [r.call_id for r in answered.tool_results] == [call.id]
    assert answer.content == "Read it."


def test_a_call_with_no_recorded_result_still_gets_one():
    segments = [{"type": "tool", "name": "run_command", "arguments": {"command": "sleep 99"}}]
    turns = to_context({"role": "assistant", "content": "", "segments": segments}, "m4", CODE)

    assert "No result was recorded" in turns[1].tool_results[0].content
    # And the replay ends on the assistant's side, never on the results.
    assert turns[-1].role == "assistant" and "the turn ended here" in turns[-1].content


def test_the_context_check_counts_replayed_calls_and_results():
    turns = to_context(ANSWER, "m1", CODE)
    assert sum(message_chars(t) for t in turns) > len(ANSWER["content"]) + 100

    model = get_model("anthropic/claude-opus-5-5")
    room_chars = context_room(model) * constants.CHARS_PER_TOKEN_ESTIMATE
    huge = {
        **ANSWER,
        "content": "short",
        "segments": [
            {
                "type": "tool",
                "name": "write_file",
                "arguments": {"path": "a", "content": "x" * room_chars},
            },
            {"type": "text", "text": "short"},
        ],
    }
    replayed = to_context(huge, "m5", offered(model, tools_for(True)))
    as_before = [ChatMessage(role="assistant", content="short")]

    assert fits_context(model, "", as_before)
    assert not fits_context(model, "", replayed)


def test_both_frontier_clients_render_a_replayed_history_without_reasoning():
    history = [ChatMessage(role="user", content="Draft it."), *to_context(ANSWER, "m1", CODE)]
    history.append(ChatMessage(role="user", content="Make the second paragraph warmer."))

    anthropic = anthropic_client._to_api_messages(history)
    assert [m["role"] for m in anthropic] == ["user", "assistant", "user", "assistant", "user"]
    blocks = anthropic[1]["content"]
    assert blocks[0] == {"type": "text", "text": "Reading the statement."}
    assert [b["id"] for b in blocks[1:]] == ["hist-m1-0", "hist-m1-1"]
    assert [b["tool_use_id"] for b in anthropic[2]["content"]] == ["hist-m1-0", "hist-m1-1"]

    items = openai_responses_client._to_input_items(history)
    kinds = [item.get("type", item.get("role")) for item in items]
    assert kinds == [
        "user",
        "assistant",
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
        "assistant",
        "user",
    ]
    assert not any(item.get("type") == "reasoning" for item in items)
    assert items[2]["call_id"] == "hist-m1-0" and "id" not in items[2]


def test_only_the_latest_answers_tool_work_is_replayed_whole():
    """Older drafts are superseded by the files on disk; the last turn's are what a
    follow-up needs. Compacting the rest halved a real project's replay (0074)."""
    from chat_kit.data.conversations import replay_all

    draft = "word " * 1_000
    answer = {
        "role": "assistant",
        "content": "Done.",
        "segments": [
            {
                "type": "tool",
                "name": "write_file",
                "arguments": {"path": "outputs/draft.md", "content": draft},
                "characters": 3_000,
                "preview": "y" * 2_000,
            },
            {"type": "text", "text": "Done."},
        ],
    }
    question = {"role": "user", "content": "Again."}
    older, _, latest = replay_all([("a1", answer), ("q2", question), ("a2", answer)], CODE)

    whole_call, whole_result = latest[0].tool_calls[0], latest[1].tool_results[0]
    assert whole_call.arguments["content"] == draft
    assert whole_result.content.startswith("y" * 2_000)

    cut_call, cut_result = older[0].tool_calls[0], older[1].tool_results[0]
    content = cut_call.arguments["content"]
    assert content.startswith(draft[: constants.REPLAY_OLDER_ARGUMENT_CHARS])
    assert "cut from an older turn's replay: 5,000 characters" in content
    assert cut_call.arguments["path"] == "outputs/draft.md"
    assert f"the first {constants.REPLAY_OLDER_PREVIEW_CHARS} of 3,000" in cut_result.content
