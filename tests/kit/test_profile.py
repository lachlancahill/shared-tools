"""
"About you": what a user says is true across all their chats (research/0074, R6).

It is in every conversation's system prompt, so the things worth pinning are where
it sits (inside each user's cached prefix, ahead of anything per project), that an
empty one changes nothing at all, and that only the user can write it.
"""

from unittest.mock import MagicMock, patch

from chat_kit import constants
from chat_kit.data.users import User
from chat_kit.prompt import build_system_prompt

CONTEXT = {"name": "Thesis", "instructions": "", "notes": "# Map", "taken_at": None}


def _user(**fields) -> User:
    return User({"id": "u1", "username": "sam", "password": "x", **fields})


def test_a_profile_sits_after_the_code_variant_and_before_the_project():
    prompt = build_system_prompt(
        "Be brief.", code_enabled=True, project=CONTEXT, profile="I teach year 9 science."
    )

    assert "# About the user" in prompt and "I teach year 9 science." in prompt
    assert prompt.index("# The code environment") < prompt.index("# About the user")
    assert prompt.index("# About the user") < prompt.index("# This conversation's project")


def test_no_profile_leaves_the_prompt_byte_identical():
    """A user who never writes one gets exactly the prompt they had before."""
    for project in (None, CONTEXT):
        before = build_system_prompt("Be brief.", code_enabled=True, project=project)
        assert (
            build_system_prompt("Be brief.", code_enabled=True, project=project, profile="  \n")
            == before
        )
    assert "# About the user" not in build_system_prompt("")


def test_a_user_without_the_field_has_an_empty_profile():
    assert _user().profile == ""


def test_the_profile_is_capped():
    user = _user()
    with patch("chat_kit.data.users.get_db") as get_db:
        user.set_profile("x" * (constants.MAX_PROFILE_CHARS + 50))

    assert len(user.profile) == constants.MAX_PROFILE_CHARS
    get_db().collection().document().update.assert_called_once_with({"profile": user.profile})


def _signed_in(app, user):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return client


def test_saving_needs_the_csrf_token(app):
    user = _user()
    user.set_profile = MagicMock()
    with patch("flask_login.utils._get_user", return_value=user):
        client = _signed_in(app, user)
        refused = client.put("/api/profile", json={"profile": "Hi"})
        saved = client.put(
            "/api/profile", json={"profile": "Hi"}, headers={"X-CSRF-Token": "token"}
        )

    assert refused.status_code == 400
    assert saved.status_code == 200
    user.set_profile.assert_called_once_with("Hi")


def test_a_profile_over_the_cap_is_refused_with_a_reason(app):
    user = _user()
    user.set_profile = MagicMock()
    with patch("flask_login.utils._get_user", return_value=user):
        response = _signed_in(app, user).put(
            "/api/profile",
            json={"profile": "x" * (constants.MAX_PROFILE_CHARS + 1)},
            headers={"X-CSRF-Token": "token"},
        )

    assert response.status_code == 400
    user.set_profile.assert_not_called()


def test_the_project_layer_says_what_is_remembered_and_how():
    prompt = build_system_prompt("", code_enabled=True, project=CONTEXT)

    assert "never the transcript of this conversation" in prompt
    assert "Standing facts and the user's preferences go in a section at the top" in prompt
    assert '"Remember this" means keep the content, not a pointer' in prompt
    assert f"Only the first {constants.MAX_PROJECT_NOTES_CHARS:,}" in prompt


def test_the_model_may_suggest_an_addition_but_never_saves_one():
    prompt = build_system_prompt("")

    assert '"About you"' in prompt
    assert "never say it is saved" in prompt


def test_the_prompts_page_offers_about_you(app):
    user = _user(profile="I speak slowly.")
    with (
        patch("flask_login.utils._get_user", return_value=user),
        patch("chat_kit.routes.prompts.prompts.list_prompts", return_value=[]),
    ):
        body = app.test_client().get("/settings").get_data(as_text=True)

    assert "About you" in body and "I speak slowly." in body
    assert f'maxlength="{constants.MAX_PROFILE_CHARS}"' in body
