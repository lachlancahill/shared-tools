"""
The suggestion store and the tools over it.

The search behaviour is worth pinning because the deduplication rule depends on
it: the model is asked to judge duplicates semantically, and it can only do that
if an empty query really does return everything.
"""

from unittest.mock import patch

from chat_kit.data import suggestions
from chat_kit.llm.base import ToolCall
from chat_kit.tools import TOOLS_BY_NAME, ToolContext, run_tool

# With the `feedback` skill loaded: the three tools are carried by it, and a call
# before it is loaded is answered with the skill body rather than run
# (tests/test_skills.py covers that gate).
CONTEXT = ToolContext(user_id="u1", username="lachlan", conversation_id="c1", skills=["feedback"])

ROWS = [
    {
        "id": "aaa",
        "title": "No way to run code",
        "missing": "There is no Python interpreter, so arithmetic cannot be checked.",
        "example_questions": ["What is 8347 * 92143?"],
        "status": "open",
        "times_raised": 3,
        "raised_by": ["lachlan"],
        "conversations": ["c0"],
        "updated_at": None,
    },
    {
        "id": "bbb",
        "title": "JavaScript pages cannot be read",
        "missing": "fetch_url returns the shell of a page that renders client-side.",
        "example_questions": ["What did the judgment on jade.io say?"],
        "status": "open",
        "times_raised": 1,
        "raised_by": ["lachlan"],
        "conversations": ["c0"],
        "updated_at": None,
    },
]


def _with_rows(rows=ROWS):
    return patch.object(suggestions, "list_all", return_value=list(rows))


def test_an_empty_query_returns_everything():
    """
    The model is told to compare against the whole list, because "same request,
    different words" is a semantic judgement no keyword matcher makes. That
    instruction is worthless if the empty query quietly filters.
    """
    with _with_rows():
        assert len(suggestions.search("")) == len(ROWS)
        assert len(suggestions.search("   ")) == len(ROWS)


def test_a_query_of_only_stopwords_returns_everything():
    """
    "what could you not do" carries no signal at all. Returning nothing would
    tell the model there is no duplicate, which is exactly when it creates one.
    """
    with _with_rows():
        assert len(suggestions.search("what could you not do")) == len(ROWS)


def test_a_real_query_narrows():
    with _with_rows():
        found = suggestions.search("javascript")

    assert [s["id"] for s in found] == ["bbb"]


def test_search_matches_example_questions_as_well_as_titles():
    """An example is often the only place the user's own vocabulary appears."""
    with _with_rows():
        found = suggestions.search("judgment")

    assert [s["id"] for s in found] == ["bbb"]


# --- The tools ---


def test_search_suggestions_lists_ids_the_model_can_update_with():
    """
    An id the model cannot see is an id it cannot pass to update_suggestion, and
    the fallback is logging a duplicate.
    """
    with _with_rows():
        rendered = run_tool(
            ToolCall(id="1", name="search_suggestions", arguments={}), CONTEXT
        ).content

    assert "aaa" in rendered
    assert "raised 3x" in rendered


def test_an_empty_store_still_invites_the_first_log():
    with patch.object(suggestions, "list_all", return_value=[]):
        rendered = run_tool(
            ToolCall(id="1", name="search_suggestions", arguments={}), CONTEXT
        ).content

    assert "log_suggestion" in rendered


def test_updating_an_id_that_does_not_exist_tells_the_model_what_to_do():
    """
    A model that invented an id must be able to recover inside the same turn -
    the alternative is a silent no-op and a gap that was never recorded.
    """
    with patch.object(suggestions, "update", return_value=None):
        rendered = run_tool(
            ToolCall(id="1", name="update_suggestion", arguments={"suggestion_id": "zzz"}),
            CONTEXT,
        ).content

    assert "search_suggestions" in rendered
    assert "log_suggestion" in rendered


def test_the_model_cannot_attribute_a_suggestion_to_someone_else():
    """
    Who raised it comes from the ToolContext, not from the model's arguments.
    `raised_by` is evidence about whose work hit the gap, so a model that decided
    to pass a username must not be able to write one.
    """
    with patch.object(suggestions, "create", return_value={"id": "new"}) as create:
        run_tool(
            ToolCall(
                id="1",
                name="log_suggestion",
                arguments={
                    "title": "No calendar access",
                    "missing": "Cannot see the user's calendar.",
                    "example_question": "Am I free on Tuesday?",
                },
            ),
            CONTEXT,
        )

    assert create.call_args.kwargs["username"] == "lachlan"
    assert create.call_args.kwargs["conversation_id"] == "c1"


def test_status_is_not_reachable_from_the_model():
    """
    Whether something is worth building is not a judgement the thing asking for
    it gets to make. There is deliberately no tool for this.
    """
    assert not any(name.endswith("status") for name in TOOLS_BY_NAME)


# --- Built and declined rows (research/0055) ---

BUILT = {**ROWS[0], "id": "ddd", "title": "No calendar", "status": "done"}
DECLINED = {
    **ROWS[1],
    "id": "eee",
    "title": "Residential egress",
    "status": "declined",
    "verdict": "Costs more than the whole budget.",
}


def test_built_suggestions_are_not_shown_to_the_model():
    """A built gap needs no defending against a duplicate; hitting it again is news."""
    with _with_rows([*ROWS, BUILT, DECLINED]):
        listed = [s["id"] for s in suggestions.search("")]
        rendered = run_tool(
            ToolCall(id="1", name="search_suggestions", arguments={}), CONTEXT
        ).content

    assert listed == ["aaa", "bbb", "eee"]
    assert "ddd" not in rendered
    assert "already built are not listed" in rendered


def test_a_declined_suggestion_is_its_reason_and_nothing_else():
    """The reason is what stops it being raised again; the description is noise by then."""
    with _with_rows([DECLINED]):
        rendered = run_tool(
            ToolCall(id="1", name="search_suggestions", arguments={}), CONTEXT
        ).content

    assert "Costs more than the whole budget." in rendered
    assert DECLINED["missing"] not in rendered
    assert DECLINED["example_questions"][0] not in rendered


def test_a_verdict_is_written_only_with_a_decline():
    with patch.object(suggestions, "_collection") as collection:
        reference = collection.return_value.document.return_value
        suggestions.set_status("eee", "declined", "  Too expensive.  ")
        declined = reference.set.call_args.args[0]
        suggestions.set_status("eee", "declined", "")
        kept = reference.set.call_args.args[0]
        suggestions.set_status("eee", "open", "ignored")
        reopened = reference.set.call_args.args[0]

    assert declined["verdict"] == "Too expensive."
    # Declined again with the box empty keeps the reason already there.
    assert "verdict" not in kept
    assert "verdict" not in reopened
