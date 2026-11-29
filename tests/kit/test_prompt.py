"""
The layered system prompt.

What matters here is that the app's half cannot be lost, and that each layer is
sent to the conversations it is for and no others. The preamble is what every
conversation gets; the code manual follows the code toggle; a skill's body
follows the load. The failure modes are silent: a user writes their own prompt
and the app's instructions go with it, or a section that should be gated rides
in every prompt and nobody notices except on the bill.
"""

from chat_kit import skills
from chat_kit.config import TOOL_FAMILIES
from chat_kit.prompt import (
    build_system_prompt,
    code_environment,
    preamble,
)

# The kit's own text for an app that offers every tool family, as the chat app does.
SYSTEM_PREAMBLE = preamble(TOOL_FAMILIES)
CODE_ENVIRONMENT = code_environment(TOOL_FAMILIES)


def test_the_preamble_survives_a_user_prompt():
    """The user's half is added to the app's half, never substituted for it."""
    built = build_system_prompt("Answer only in French.")

    assert "Answer only in French." in built
    assert "fetch_url" in built
    assert "load_skill" in built


def test_an_empty_user_prompt_leaves_no_trailing_section():
    """
    A conversation created before the prompt library stores "" and must still get
    a working prompt rather than a trailing empty section.
    """
    built = build_system_prompt("")

    assert "Your instructions" not in built
    # The skills index is the last app section, so the prompt ends on its last
    # line - whichever skill that is.
    assert built.rstrip().endswith(skills.SKILLS[-1].summary)


def test_the_layers_come_in_cache_order():
    """
    Order is not cosmetic. The preamble and the code variant are identical across
    conversations with the same toggle, a loaded skill changes once per load, and
    the user's half differs per conversation - so that is the order, shared prefix
    first, and reversing any pair would cost real money without changing any
    visible behaviour.
    """
    built = build_system_prompt("Be terse.", code_enabled=True, skills=["feedback"])

    assert (
        built.index("Today's date")
        < built.index("# The code environment")
        < built.index("# Skills")
        < built.index("# The `feedback` skill")
        < built.index("Be terse.")
    )


def test_the_suggestion_protocol_is_behind_the_feedback_skill():
    """
    research/0039 moved the protocol and the three tools out of every prompt.
    Two things have to hold for it to still fire: the always-on index has to say
    to load `feedback` unprompted - nobody is going to ask - and the loaded body
    has to carry the protocol and the tools, since they are nowhere else.
    """
    without = build_system_prompt("")
    assert "`feedback`" in without
    assert "unprompted" in without
    assert "search_suggestions" not in without

    with_skill = build_system_prompt("", skills=["feedback"])
    assert "on your own initiative" in with_skill
    assert "### `search_suggestions`" in with_skill
    assert "### `log_suggestion`" in with_skill
    assert "### `update_suggestion`" in with_skill


def test_the_code_manual_follows_the_code_toggle():
    """
    The code environment's instructions are a third of the old preamble and were
    sent to the 92% of conversations that could not run code. Now they follow the
    same switch the tool list does: with the tools comes the manual, without them
    one sentence saying the environment exists.
    """
    off = build_system_prompt("", code_enabled=False)
    on = build_system_prompt("", code_enabled=True)

    assert "starts in the workspace root" in on
    assert "starts in the workspace root" not in off
    assert "can enable it" in off
    assert "# The code environment" in off and "# The code environment" in on


def test_the_preamble_tells_the_model_where_a_command_starts():
    """
    It used to say "use absolute paths", meaning only that a `cd` does not
    survive between calls - and the model read it as "the working directory is
    not to be trusted". Never having been told the workspace's absolute path, it
    guessed `/`, then `/tmp`, and burned six tool calls finding out. The path
    itself cannot go in the preamble: it contains the conversation id, and the
    preamble has to stay byte-identical across conversations to sit inside the
    cached prefix. The invariant is what carries the information.

    See research/debug/2026-08-11-model-cd-away-from-the-workspace.md.
    """
    assert "starts in the workspace root" in CODE_ENVIRONMENT
    assert "use absolute paths" not in CODE_ENVIRONMENT.lower()
    # And no conversation-specific path leaked in while fixing it, which would
    # give every conversation its own prompt prefix and its own cache.
    assert "/home/sandbox/workspaces" not in build_system_prompt("", code_enabled=True)


def test_the_preamble_is_the_same_for_every_conversation():
    """
    Nothing per conversation may reach the preamble - not a path, not a loaded
    skill, not the user's half - or the shared cached prefix is per conversation
    and worth nothing. The only moving part is the date.
    """
    assert "{today}" in SYSTEM_PREAMBLE
    assert SYSTEM_PREAMBLE.count("{") == 1


def test_the_preamble_says_how_to_work_on_the_users_material():
    """Drafting for someone is as common as answering, and only the preamble survives
    a user's own prompt (research/0074, R4)."""
    prompt = build_system_prompt("You are a pirate.")

    assert "# Working on something for the user" in prompt
    assert "change only what was asked" in prompt
    assert "Finish the work now" in prompt
    assert (
        prompt.index("# Answering")
        < prompt.index("# Working on something")
        < prompt.index("# Tools")
    )


def test_the_preamble_names_no_deferred_tool():
    """A deferred tool is never sent, so prose naming it sends the model after a tool
    it was not offered (CLAUDE.md; research/0039)."""
    from chat_kit.tools import TOOLS_WITH_CODE

    deferred = [spec.name for spec in TOOLS_WITH_CODE if spec.skill]
    assert deferred
    for name in deferred:
        assert name not in SYSTEM_PREAMBLE, name


def test_documents_are_read_and_data_is_aggregated():
    """Six sentences told the model to sample; they were written for data (0074, R1)."""
    from chat_kit.tools import TOOLS_BY_NAME, skill_body

    assert "Data and documents are read differently" in CODE_ENVIRONMENT
    assert "is paid for" not in CODE_ENVIRONMENT
    assert "It is not free" not in CODE_ENVIRONMENT
    assert "too large to read" not in TOOLS_BY_NAME["run_command"].description
    assert "rather than reading a large file whole" not in TOOLS_BY_NAME["read_file"].description
    assert "read what you need rather than the whole thing" not in skill_body("attachments")


def test_an_apps_own_layer_follows_the_preamble_and_is_absent_when_empty():
    """`AppConfig.about` is the app's: inside the shared prefix, after the kit's preamble.
    Empty, the prompt is exactly what it was before apps had a layer, so the chat app's
    cached prefix did not move when it became an app on the kit (research/0007)."""
    from dataclasses import replace

    from chat_kit import config
    from tests.kit.conftest import TEST_CONFIG

    plain = build_system_prompt("Be terse.")
    config.configure(replace(TEST_CONFIG, about="# This app\n\nYou coach strength training."))
    try:
        built = build_system_prompt("Be terse.")
    finally:
        config.configure(TEST_CONFIG)

    assert "# This app" not in plain
    assert (
        built.index("# Tools") < built.index("# This app") < built.index("# The code environment")
    )
    assert built.replace("# This app\n\nYou coach strength training.\n\n", "") == plain
