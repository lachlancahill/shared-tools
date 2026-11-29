"""
Skills: instructions and tools the model fetches rather than always carries.

Two registries have to agree - `skills.SKILLS` names tools, `tools.TOOLS` names
skills - and neither imports the other, so this file is what holds them
together. The rest pins the gate: a deferred tool is never in a sent list, is
answered with its skill's body until the skill is loaded, and has its arguments
checked here because the provider never saw its schema. See research/0039.
"""

from unittest.mock import patch

import pytest

from chat_kit import skills
from chat_kit.data import conversations, suggestions
from chat_kit.data.conversations import Conversation
from chat_kit.llm.base import ToolCall
from chat_kit.tools import (
    TOOLS,
    TOOLS_BY_NAME,
    ToolContext,
    run_tool,
    shown,
    skill_body,
    tools_for,
)
from chat_kit.tools.skill import check_arguments, check_schema

DEFERRED = [spec for spec in TOOLS if spec.skill is not None]


def _context(loaded=()) -> ToolContext:
    return ToolContext(user_id="u1", username="lachlan", conversation_id="c1", skills=list(loaded))


def _no_persist():
    return patch.object(conversations, "add_skill")


# --- The two registries agree ---


def test_every_tool_a_skill_names_is_registered_and_points_back():
    for skill in skills.SKILLS:
        for name in skill.tools:
            assert TOOLS_BY_NAME[name].skill == skill.name


def test_every_deferred_tool_is_carried_by_exactly_one_skill():
    """
    A tool in two skills would be documented twice and callable from either; a
    tool naming a skill that does not list it would be callable from nowhere.
    """
    for spec in DEFERRED:
        carriers = [skill for skill in skills.SKILLS if spec.name in skill.tools]
        assert [skill.name for skill in carriers] == [spec.skill]
        assert skills.carrying(spec.name) is carriers[0]


def test_every_skill_has_a_summary_and_a_body_and_is_in_the_index():
    index = skills.index(tool_groups=("nz-law", "photo-ocr"))
    for skill in skills.SKILLS:
        assert skill.summary.strip() and skill.prose.strip()
        assert f"`{skill.name}`" in index


def test_the_index_says_it_is_complete():
    """
    A list that reads as something learned once is one the model extends with
    names that were never in it (the clinic app 0132). It has to say it is the whole list.
    """
    assert "all the skills there are" in skills.index()


def test_no_deferred_tool_is_ever_sent():
    """
    The tool array may not change with what is loaded, and the saving is the
    absence: a deferred tool in either sent list is in every context.
    """
    sent = {spec.name for spec in tools_for(False)} | {spec.name for spec in tools_for(True)}
    assert not sent & {spec.name for spec in DEFERRED}
    assert {"load_skill", "use_skill_tool"} <= sent


# --- The validator, and the registry held to it ---


def test_every_deferred_schema_is_one_the_validator_understands():
    """
    The provider is not checking these, so a construct `check_arguments` skips is
    an argument nobody checks. Raising here is what makes a hand-rolled validator
    defensible: a tool added later with an array argument fails the suite.
    """
    for spec in DEFERRED:
        check_schema(spec.parameters)


def test_the_validator_refuses_what_it_does_not_check():
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {"rows": {"type": "array"}}})
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {"n": {"type": "string", "pattern": "x"}}})


def test_the_validator_checks_each_record_of_an_array_of_records():
    """Legal's marking: every issue is a record, and `spotted` is true or false."""
    schema = {
        "type": "object",
        "properties": {
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"topic": {"type": "string"}, "spotted": {"type": "boolean"}},
                    "required": ["topic", "spotted"],
                },
            }
        },
        "required": ["issues"],
    }
    check_schema(schema)
    good = {"topic": "6", "spotted": False}
    assert check_arguments("mark", schema, {"issues": [good]}) == ""
    assert "Item 2" in check_arguments("mark", schema, {"issues": [good, {"topic": "6"}]})
    assert "boolean" in check_arguments("mark", schema, {"issues": [{**good, "spotted": 1}]})
    assert "Item 2" in check_arguments("mark", schema, {"issues": [good, "x"]})


def test_the_validator_names_the_argument():
    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "count": {"type": "number"},
            "kind": {"type": "string", "enum": ["gap", "bug"]},
        },
        "required": ["title"],
    }
    assert check_arguments("t", schema, {"title": "x"}) == ""
    assert "'title'" in check_arguments("t", schema, {})
    assert "'title'" in check_arguments("t", schema, {"title": ""})
    assert "no argument 'colour'" in check_arguments("t", schema, {"title": "x", "colour": "red"})
    assert "should be a number" in check_arguments("t", schema, {"title": "x", "count": "3"})
    assert "should be a number" in check_arguments("t", schema, {"title": "x", "count": True})
    assert "one of: gap, bug" in check_arguments("t", schema, {"title": "x", "kind": "typo"})
    # An optional argument padded out as empty is read as not given.
    assert check_arguments("t", schema, {"title": "x", "kind": ""}) == ""


# --- The body ---


def test_the_body_carries_each_moved_description_verbatim():
    """
    These strings were in every request until research/0039 moved them. A move
    goes wrong quietly, so every one of them is asserted present in the body,
    with its schema, because the body is now the only place the model reads them.
    """
    body = skill_body("feedback")
    for name in skills.SKILLS_BY_NAME["feedback"].tools:
        spec = TOOLS_BY_NAME[name]
        assert f"### `{name}`" in body
        assert spec.description in body
        for argument in spec.parameters["properties"]:
            assert f'"{argument}"' in body
    assert "use_skill_tool" in body


# --- load_skill ---


def test_loading_records_the_skill_on_the_turn_and_the_conversation():
    context = _context()
    with _no_persist() as persisted:
        result = run_tool(
            ToolCall(id="1", name="load_skill", arguments={"name": "feedback"}), context
        )

    assert context.skills == ["feedback"]
    persisted.assert_called_once_with("c1", "feedback")
    assert result.content.startswith("# The `feedback` skill")


def test_loading_twice_is_harmless_and_says_so():
    context = _context(["feedback"])
    with _no_persist() as persisted:
        result = run_tool(
            ToolCall(id="1", name="load_skill", arguments={"name": "feedback"}), context
        )

    assert "already loaded" in result.content
    persisted.assert_not_called()


def test_an_unknown_skill_is_answered_with_the_names_that_exist():
    with _no_persist():
        result = run_tool(
            ToolCall(id="1", name="load_skill", arguments={"name": "finance"}), _context()
        )

    assert "no skill named `finance`" in result.content
    assert "feedback" in result.content


# --- The gate ---


def test_a_deferred_tool_called_before_its_skill_is_loaded_gets_the_body_and_loads_it():
    """
    The round trip is the same as telling the model to load the skill; this way
    the instructions are in front of it when it calls again.
    """
    context = _context()
    envelope = ToolCall(
        id="1",
        name="use_skill_tool",
        arguments={"name": "log_suggestion", "arguments": {"title": "x"}},
    )
    with _no_persist(), patch.object(suggestions, "create") as log:
        result = run_tool(envelope, context)

    assert "was not loaded" in result.content
    assert "# The `feedback` skill" in result.content
    assert context.skills == ["feedback"]
    log.assert_not_called()


def test_a_direct_call_to_a_deferred_tool_goes_through_the_same_gate():
    """
    A model on an OpenAI-shaped gateway can emit a name that is in no array. It
    is not a way around the skill: the same refusal, the same load.
    """
    context = _context()
    with _no_persist(), patch.object(suggestions, "list_all") as list_all:
        result = run_tool(ToolCall(id="1", name="search_suggestions", arguments={}), context)

    assert "was not loaded" in result.content
    assert context.skills == ["feedback"]
    list_all.assert_not_called()


def test_a_loaded_deferred_tool_runs_through_the_envelope():
    envelope = ToolCall(
        id="1", name="use_skill_tool", arguments={"name": "search_suggestions", "arguments": {}}
    )
    with patch.object(suggestions, "list_all", return_value=[]):
        result = run_tool(envelope, _context(["feedback"]))

    assert result.call_id == "1"
    assert "not loaded" not in result.content
    assert "Nothing is open, planned or declined" in result.content


def test_bad_arguments_to_a_deferred_tool_are_named_not_run():
    envelope = ToolCall(
        id="1",
        name="use_skill_tool",
        arguments={"name": "log_suggestion", "arguments": {"title": "x", "colour": "red"}},
    )
    with patch.object(suggestions, "create") as log:
        result = run_tool(envelope, _context(["feedback"]))

    assert result.content.startswith("Error:")
    # The first problem, named: a required argument that was not given.
    assert "'missing'" in result.content
    log.assert_not_called()


def test_an_envelope_whose_arguments_are_not_an_object_is_refused():
    envelope = ToolCall(
        id="1", name="use_skill_tool", arguments={"name": "search_suggestions", "arguments": "x"}
    )
    result = run_tool(envelope, _context(["feedback"]))

    assert result.content.startswith("Error:")
    assert "object" in result.content


def test_an_unknown_tool_never_names_a_tool_from_an_unloaded_skill():
    """Naming one would advertise something the model then could not call."""
    before = run_tool(ToolCall(id="1", name="do_magic", arguments={}), _context()).content
    after = run_tool(
        ToolCall(id="1", name="do_magic", arguments={}), _context(["feedback"])
    ).content

    assert "log_suggestion" not in before
    assert "load_skill" in before
    assert "log_suggestion" in after


# --- Display ---


def test_the_timeline_sees_the_tool_inside_the_envelope():
    envelope = ToolCall(
        id="1", name="use_skill_tool", arguments={"name": "log_suggestion", "arguments": {"a": 1}}
    )
    seen = shown(envelope)
    assert (seen.id, seen.name, seen.arguments) == ("1", "log_suggestion", {"a": 1})

    plain = ToolCall(id="2", name="web_search", arguments={"query": "x"})
    assert shown(plain) is plain

    malformed = ToolCall(id="3", name="use_skill_tool", arguments={"name": "x"})
    assert shown(malformed) is malformed


# --- Storage ---


def test_a_conversation_reads_its_skills_and_an_old_one_reads_none():
    base = {"id": "c1", "user_id": "u1"}
    assert Conversation.from_dict({**base, "skills": ["feedback"]}).skills == ("feedback",)
    assert Conversation.from_dict(base).skills == ()
