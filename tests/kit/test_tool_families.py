"""
An app offers only some of the kit's tool families (research/0007 D10), and may write
its own preamble.

What matters: a family that is off is absent from all three places a model could
learn of it - the tools sent, the skills index and the prompt - and cannot be run if
the model guesses its name. The two heavy groups are off unless an app asks for them.
"""

from dataclasses import replace

import pytest

from chat_kit import config, skills, tool_groups
from chat_kit.llm.base import ToolCall
from chat_kit.prompt import build_system_prompt
from chat_kit.tools import ToolContext, run_tool, tools_for
from tests.kit.conftest import TEST_CONFIG

WEB_TOOLS = {"web_search", "fetch_url", "browse"}


@pytest.fixture
def app_with(request):
    """Install a variant of the test app for one test, then put the full one back."""

    def install(**changes):
        config.configure(replace(TEST_CONFIG, **changes))

    yield install
    config.configure(TEST_CONFIG)


def test_an_app_without_the_web_has_no_web_tools_text_or_calls(app_with):
    app_with(tools=(config.IMAGES, config.FEEDBACK))

    sent = {spec.name for spec in tools_for(code_enabled=True)}
    prompt = build_system_prompt("", code_enabled=True)
    result = run_tool(
        ToolCall(id="c1", name="fetch_url", arguments={"url": "https://example.com"}),
        ToolContext("u1", "sam", "c1"),
    )

    assert not sent & WEB_TOOLS
    assert "fetch_url" not in prompt and "web search" not in prompt
    assert "# Tools" in prompt  # the loop's budget is still said
    assert result.failed and "no tool named" in result.content


def test_a_family_that_is_off_leaves_the_index_and_cannot_be_loaded(app_with):
    app_with(tools=(config.WEB,))

    index = skills.index()
    result = run_tool(
        ToolCall(
            id="c1",
            name="use_skill_tool",
            arguments={"name": "generate_image", "arguments": {"prompt": "a cat"}},
        ),
        ToolContext("u1", "sam", "c1", skills=("images",)),
    )

    assert "`images`" not in index and "`dashboards`" not in index
    assert "`attachments`" in index  # uploads are every app's
    assert result.failed and "not available" in result.content


def test_nz_law_and_photo_reading_are_off_unless_an_app_offers_them(app_with):
    app_with(tools=config.DEFAULT_TOOLS)

    assert tool_groups.available("sam") == ()
    assert "`nz-law`" not in skills.index(("nz-law",))
    with pytest.raises(ValueError):
        tool_groups.validate(["nz-law"], "sam")


def test_a_group_that_is_offered_but_off_is_named_so_the_person_can_turn_it_on(app_with):
    """A chat without NZ law hunted a site that blocks cloud servers (shared-tools 0022 D5)."""
    app_with(tools=(*config.DEFAULT_TOOLS, config.NZ_LAW))

    assert "New Zealand law - " in skills.index()
    assert "New Zealand law - " not in skills.index(("nz-law",))

    app_with(tools=(*config.DEFAULT_TOOLS, config.NZ_LAW), always_on=(config.NZ_LAW,))
    assert "New Zealand law - " not in skills.index()


def test_the_tool_lists_are_fixed_objects_per_app(app_with):
    """The cache needs the same list every time within an app, and the right one
    after the app changes."""
    first = tools_for(code_enabled=False)
    assert tools_for(code_enabled=False) is first

    app_with(tools=())
    assert not {spec.name for spec in tools_for(code_enabled=False)} & WEB_TOOLS


def test_an_apps_own_preamble_replaces_the_kits(app_with):
    app_with(preamble="You coach strength training. Today is {today}.\n")

    built = build_system_prompt("Be terse.")

    assert built.startswith("You coach strength training. Today is ")
    assert "{today}" not in built
    assert "# Answering" not in built
    assert built.index("# Skills") < built.index("Be terse.")


def test_an_unknown_family_is_refused():
    with pytest.raises(ValueError, match="Unknown tool families"):
        config.configure(replace(TEST_CONFIG, tools=("web", "telepathy")))
    config.configure(TEST_CONFIG)
