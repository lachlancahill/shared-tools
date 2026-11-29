"""
An app's own tools and skills (shared-tools 0010), and chats that start with a skill.

These guard the seam every app's domain hangs on: an app's tools must reach the model
after the kit's without moving them (the cached prefix), be dispatched like the kit's,
and be named on the page from the same spec; a registry that disagrees with itself
must stop the app at start, not fail on every call.
"""

from dataclasses import replace
from unittest.mock import patch

import pytest

from chat_kit import config, skills, tools
from chat_kit.data import conversations
from chat_kit.data.users import User
from chat_kit.llm.base import ToolCall
from chat_kit.skills import Skill
from chat_kit.tools import Display, ToolContext, ToolSpec, run_tool, tools_for
from tests.kit.conftest import TEST_CONFIG

TOPIC = {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]}


def look_up(topic: str, context: ToolContext) -> str:
    return f"{topic}, for {context.username}"


LOOK_UP = ToolSpec(
    "look_up_topic",
    "Look a topic up.",
    TOPIC,
    look_up,
    display=Display(
        "search",
        "Looking up",
        "Looked up",
        "looked up a topic",
        "looked up # topics",
        detail="topic",
    ),
)
SET_DRILL = ToolSpec("set_drill", "Set a drill on a topic.", TOPIC, look_up, skill="drills")
DRILLS = Skill(
    "drills",
    "When the student wants drills.",
    "Drill one point at a time.",
    ("set_drill",),
    "Drills",
)
APP = replace(TEST_CONFIG, app_tools=(LOOK_UP, SET_DRILL), app_skills=(DRILLS,))


@pytest.fixture
def own_tools():
    kit_sent = tools_for(False)
    config.configure(APP)
    yield kit_sent
    config.configure(TEST_CONFIG)


def test_an_apps_tools_follow_the_kits_and_run_like_them(own_tools):
    sent = tools_for(False)
    # The kit's tools keep their place, so a kit app's cached prefix is untouched.
    assert sent[: len(own_tools)] == own_tools
    assert sent[len(own_tools) :] == (LOOK_UP,)
    # A tool its skill carries is never sent, and is gated like the kit's.
    assert "drills" in skills.index()
    context = ToolContext(user_id="u1", username="sam", conversation_id="c1", skills=[])
    with patch.object(conversations, "add_skill"):
        refused = run_tool(ToolCall("1", "set_drill", {"topic": "bail"}), context)
    assert refused.failed and "Drill one point at a time." in refused.content

    ran = run_tool(ToolCall("2", "look_up_topic", {"topic": "bail"}), context)
    assert (ran.failed, ran.content) == (False, "bail, for sam")
    assert tools.display_table() == {
        "look_up_topic": {
            "icon": "search",
            "now": "Looking up",
            "done": "Looked up",
            "one": "looked up a topic",
            "many": "looked up # topics",
            "detail": "topic",
            "counted_with": "",
        }
    }


@pytest.mark.parametrize(
    "app",
    [
        # A name the kit already has.
        replace(TEST_CONFIG, app_tools=(replace(LOOK_UP, name="web_search"),)),
        # A skill carrying a tool nobody registered.
        replace(TEST_CONFIG, app_skills=(DRILLS,)),
        # A tool naming a skill that does not carry it.
        replace(TEST_CONFIG, app_tools=(SET_DRILL,), app_skills=(replace(DRILLS, tools=()),)),
    ],
)
def test_a_registry_that_disagrees_stops_the_app(app):
    try:
        with pytest.raises(ValueError):
            config.configure(app)
    finally:
        config.configure(TEST_CONFIG)


class Created(Exception):
    """Raised in place of creating the conversation: the test has what it needs."""


@pytest.fixture
def signed_in(client):
    user = User({"id": "u1", "username": "sam", "password": "x"})
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "token"
    with patch("flask_login.utils._get_user", return_value=user):
        yield client


def test_a_new_chat_starts_with_the_skills_it_was_opened_with(signed_in):
    with (
        patch.object(conversations, "create_conversation", side_effect=Created) as create,
        pytest.raises(Created),
    ):
        signed_in.post("/api/chat", json={"message": "Draw a boat", "skills": ["images"]})
    assert create.call_args.kwargs["skills"] == ("images",)

    # Only a skill this chat could load itself: nothing is created for any other.
    with patch.object(conversations, "create_conversation") as create:
        refused = signed_in.post("/api/chat", json={"message": "Hi", "skills": ["no-such-skill"]})
    assert b"does not exist" in refused.data
    create.assert_not_called()
