"""
The three budgets that make a 200-iteration tool loop safe.

At 12 iterations the count was the only limit that could bind. At 200 it is the
least likely of the three, and the other two fail in ways the old cap never
could: a turn that outruns Cloud Run's request timeout, or one that outgrows the
model's context window, delivers nothing at all. See research/0021.
"""

import time

import pytest

from chat_kit import constants
from chat_kit.llm import Usage
from chat_kit.llm.base import ChatMessage, ToolResult
from chat_kit.turn import _cost_of, _stop_reason, _trim_tool_output

FAR_FUTURE = float("inf")


def test_the_loop_runs_freely_inside_every_budget():
    assert _stop_reason(0, FAR_FUTURE, 0.0, None) is None
    assert _stop_reason(199, FAR_FUTURE, 0.01, 5.0) is None


def test_the_iteration_cap_still_ends_the_loop():
    assert _stop_reason(constants.MAX_TOOL_ITERATIONS, FAR_FUTURE, 0.0, None) == "iterations"


def test_a_passed_deadline_ends_the_loop():
    """
    Cloud Run kills the request at 1800s. Ending on our own deadline is what
    turns "the connection died mid-answer" into "answered with what it had".
    """
    assert _stop_reason(1, time.monotonic() - 1, 0.0, None) == "time"


def test_reaching_the_remaining_cap_ends_the_loop():
    """
    The cap is checked against a figure the loop tracks itself. Re-reading the
    user each iteration would be 200 round trips to a database on the other side
    of the Pacific.
    """
    assert _stop_reason(1, FAR_FUTURE, 2.50, 2.50) == "spend"
    assert _stop_reason(1, FAR_FUTURE, 2.49, 2.50) is None


def test_no_cap_means_no_spend_budget():
    """A usage_cap of 0 means unlimited (User.is_over_cap), and must stay that way."""
    assert _stop_reason(1, FAR_FUTURE, 999.0, None) is None


# --- Context trimming ---


def _tool_message(size: int) -> ChatMessage:
    return ChatMessage(
        role="tool",
        content="",
        tool_results=(ToolResult(call_id="1", name="fetch_url", content="x" * size),),
    )


def test_output_under_the_budget_is_left_alone():
    history = [_tool_message(1_000), _tool_message(1_000)]
    indices = [0, 1]

    total = _trim_tool_output(history, indices, 2_000)

    assert total == 2_000
    assert len(history[0].tool_results[0].content) == 1_000


def test_the_oldest_output_is_trimmed_first():
    """
    Oldest-first, because the model has already read and summarised those results
    - the newest is the one it asked for and has not seen.
    """
    size = constants.TOOL_OUTPUT_CHAR_BUDGET
    history = [_tool_message(size), _tool_message(size)]
    indices = [0, 1]

    total = _trim_tool_output(history, indices, size * 2)

    assert len(history[0].tool_results[0].content) < size
    assert len(history[1].tool_results[0].content) == size
    assert total < size * 2


def test_the_newest_result_is_never_trimmed():
    """
    Trimming the result the model is about to read would answer its question with
    a note saying the answer was removed.
    """
    huge = constants.TOOL_OUTPUT_CHAR_BUDGET * 3
    history = [_tool_message(huge)]
    indices = [0]

    _trim_tool_output(history, indices, huge)

    assert len(history[0].tool_results[0].content) == huge


def test_a_trimmed_result_says_it_was_trimmed():
    """
    A truncated result that does not announce itself invites the model to report
    the source as empty - the same failure mode fetch_url's extraction note
    exists for (research/0018).
    """
    size = constants.TOOL_OUTPUT_CHAR_BUDGET
    history = [_tool_message(size), _tool_message(size)]

    _trim_tool_output(history, [0, 1], size * 2)

    assert "trimmed" in history[0].tool_results[0].content


# --- Cost ---


def test_the_providers_own_cost_wins():
    """DeepInfra reports what it actually charged; a price table can drift."""
    model = _AnyModel()
    usage = Usage(prompt_tokens=1_000, completion_tokens=100, provider_cost=0.0042)

    assert _cost_of(model, usage) == 0.0042


def test_cost_falls_back_to_the_table_with_the_cache_discount():
    from chat_kit.llm import get_model

    model = get_model("anthropic/claude-sonnet-5-5")
    usage = Usage(prompt_tokens=10_000, completion_tokens=0, cached_prompt_tokens=10_000)

    # All ten thousand tokens were cache hits: $2 a million at 0.05x on Sonnet 5.5.
    assert _cost_of(model, usage) == pytest.approx(10_000 * 2.00 * 0.05 / 1_000_000)


class _AnyModel:
    """A model that would make cost() obvious if it were wrongly consulted."""

    def cost(self, *args, **kwargs) -> float:
        return 999.0
