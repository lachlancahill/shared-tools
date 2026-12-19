"""
The admin console's authorisation boundary.

The whole mechanism is a username comparison, so the tests that matter are the
ones proving the comparison is actually reached on every admin route - not that
the page renders.
"""

import re
from unittest.mock import patch

import pytest
from werkzeug.security import check_password_hash

from chat_kit.constants import ADMIN_USERNAME
from chat_kit.data.users import User


def make_user(username: str, user_id: str = "u1") -> User:
    return User({"id": user_id, "username": username, "password": "x", "usage_cap": 0.0})


ADMIN_PATHS = [
    "/admin/",
    "/admin/users",
    "/admin/users/u1/cap",
    "/admin/users/u1/model",
    "/admin/usage",
    "/admin/api/usage?days=30",
    "/admin/suggestions",
]


def test_only_the_configured_username_is_admin():
    assert make_user(ADMIN_USERNAME).is_admin is True
    assert make_user("someone-else").is_admin is False


def test_admin_username_is_lowercase():
    """
    Usernames are stored lowercased on both create and lookup, so an admin
    username with any uppercase in it could never match a stored user.
    """
    assert ADMIN_USERNAME.lower() == ADMIN_USERNAME


@pytest.mark.parametrize("path", ADMIN_PATHS)
def test_admin_routes_redirect_anonymous_users(client, path):
    response = client.get(path)

    assert response.status_code in (302, 401, 405)
    if response.status_code == 302:
        assert "/login" in response.headers["Location"]


def test_admin_page_is_hidden_from_a_logged_in_non_admin(app):
    """404 rather than 403, so the console does not advertise itself."""
    with patch("flask_login.utils._get_user", return_value=make_user("someone-else")):
        response = app.test_client().get("/admin/")

    assert response.status_code == 404


def test_cap_update_is_refused_for_a_logged_in_non_admin(app):
    """
    The gate is on the route, not the template.

    Hiding the sidebar link from a non-admin is cosmetic - this is the check
    that stops one being posted directly.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user("someone-else")),
        patch.object(User, "get_by_id") as get_by_id,
    ):
        app.config["WTF_CSRF_ENABLED"] = False
        response = app.test_client().post(
            "/admin/users/u1/cap",
            data={"usage_cap": "500"},
            headers={"X-CSRF-Token": "irrelevant"},
        )

    assert response.status_code in (400, 404)
    # The target user must never even be loaded, let alone written.
    get_by_id.assert_not_called()


def test_a_non_numeric_cap_is_rejected_rather_than_raising(app):
    """
    A number input does not stop a hand-written POST carrying "abc"; parsing it
    is a real boundary, so it must produce a message rather than a 500.
    """
    target = make_user("someone-else")

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_usage_cap") as set_usage_cap,
    ):
        client = app.test_client()
        with client.session_transaction() as session:
            session["_csrf_token"] = "token"
        response = client.post(
            "/admin/users/u1/cap",
            data={"usage_cap": "abc"},
            headers={"X-CSRF-Token": "token"},
        )

    assert response.status_code == 302
    set_usage_cap.assert_not_called()


@pytest.mark.parametrize("value", ["-1", "999999"])
def test_an_out_of_range_cap_is_rejected(app, value):
    target = make_user("someone-else")

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_usage_cap") as set_usage_cap,
    ):
        client = app.test_client()
        with client.session_transaction() as session:
            session["_csrf_token"] = "token"
        response = client.post(
            "/admin/users/u1/cap",
            data={"usage_cap": value},
            headers={"X-CSRF-Token": "token"},
        )

    assert response.status_code == 302
    set_usage_cap.assert_not_called()


def test_admin_can_set_a_cap(app):
    target = make_user("someone-else")

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_usage_cap") as set_usage_cap,
    ):
        client = app.test_client()
        with client.session_transaction() as session:
            session["_csrf_token"] = "token"
        response = client.post(
            "/admin/users/u1/cap",
            data={"usage_cap": "25.50"},
            headers={"X-CSRF-Token": "token"},
        )

    assert response.status_code == 302
    set_usage_cap.assert_called_once_with(25.50)


def test_zero_is_a_valid_cap_meaning_no_cap(app):
    """User.is_over_cap treats 0 as uncapped, so it must be settable."""
    target = make_user("someone-else")

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_usage_cap") as set_usage_cap,
    ):
        client = app.test_client()
        with client.session_transaction() as session:
            session["_csrf_token"] = "token"
        client.post(
            "/admin/users/u1/cap",
            data={"usage_cap": "0"},
            headers={"X-CSRF-Token": "token"},
        )

    set_usage_cap.assert_called_once_with(0.0)


# --- The default model (research/0041) ---


def _as_admin(app, method: str, path: str, **kwargs):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return getattr(client, method)(path, headers={"X-CSRF-Token": "token"}, **kwargs)


def test_admin_can_set_a_users_default_model(app):
    from tests.kit.conftest import TEST_CONFIG

    target = make_user("someone-else")
    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_last_model") as set_last_model,
    ):
        response = _as_admin(
            app, "post", "/admin/users/u1/model", data={"model_id": TEST_CONFIG.default_model_id}
        )

    assert response.status_code == 302
    set_last_model.assert_called_once_with(TEST_CONFIG.default_model_id)


def test_an_unknown_model_id_is_refused_rather_than_stored(app):
    """
    `get_model` falls back to the default for an unknown id, so without this
    check a typo would be accepted and silently become the default model.
    """
    target = make_user("someone-else")
    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_id", return_value=target),
        patch.object(User, "set_last_model") as set_last_model,
    ):
        response = _as_admin(app, "post", "/admin/users/u1/model", data={"model_id": "nope/nope"})

    assert response.status_code == 302
    set_last_model.assert_not_called()


def test_the_users_page_shows_each_users_default_model_resolved(app):
    """A retired id shows the model the next chat will actually open with."""
    from chat_kit.llm import get_model
    from tests.kit.conftest import TEST_CONFIG

    retired = User(
        {"id": "u2", "username": "old", "password": "x", "last_model_id": "retired/model"}
    )
    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "list_all", return_value=[retired]),
    ):
        response = _as_admin(app, "get", "/admin/")

    page = response.get_data(as_text=True)
    assert response.status_code == 200
    selected = re.search(r'<option value="([^"]+)"\s+selected>', page)
    assert selected and selected.group(1) == TEST_CONFIG.default_model_id
    assert get_model(TEST_CONFIG.default_model_id).display_name in page


# --- Hand-entered suggestions ---


def post_new_account(app, taken: bool = False, **form):
    """Post the console's create-account form as the admin; return what was created."""
    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(User, "get_by_username", return_value=make_user("sam") if taken else None),
        patch.object(User, "create", side_effect=lambda *a: make_user(a[0], "new")) as create,
    ):
        client = app.test_client()
        with client.session_transaction() as session:
            session["_csrf_token"] = "token"
        response = client.post(
            "/admin/users",
            data={"username": "Sam ", "password": "long enough pw", "usage_cap": "5", **form},
            headers={"X-CSRF-Token": "token"},
        )
    assert response.status_code == 302
    return create


def test_admin_can_create_an_account_with_a_hashed_password(app):
    create = post_new_account(app)

    username, password_hash, usage_cap = create.call_args.args
    assert (username, usage_cap) == ("Sam", 5.0)
    assert check_password_hash(password_hash, "long enough pw")


@pytest.mark.parametrize(
    "form",
    [{"password": "short"}, {"username": ""}, {"usage_cap": "abc"}, {"usage_cap": "-1"}],
)
def test_an_account_the_rules_refuse_is_not_created(app, form):
    """The console holds new accounts to signup's rules: no invite code is no lower bar."""
    assert not post_new_account(app, **form).called


def test_a_taken_username_is_not_created_again(app):
    assert not post_new_account(app, taken=True).called


def test_admin_can_record_a_suggestion_by_hand(app):
    from chat_kit.data import suggestions

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(
            suggestions, "create", return_value={"id": "abc12345", "title": "T"}
        ) as create,
    ):
        response = _as_admin(
            app,
            "post",
            "/admin/suggestions",
            data={"title": "Read spreadsheets", "missing": "No xlsx", "example_question": ""},
        )

    assert response.status_code == 302
    create.assert_called_once_with(
        "Read spreadsheets", "No xlsx", "", username=ADMIN_USERNAME, conversation_id=""
    )


def test_a_suggestion_without_a_title_or_description_is_not_recorded(app):
    from chat_kit.data import suggestions

    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(suggestions, "create") as create,
    ):
        response = _as_admin(app, "post", "/admin/suggestions", data={"title": "T", "missing": " "})

    assert response.status_code == 302
    create.assert_not_called()


# --- The usage chart's data ---


def test_usage_data_names_users_and_models_and_keeps_a_retired_model(app):
    from chat_kit.data import usage
    from chat_kit.llm import get_model
    from tests.kit.conftest import TEST_CONFIG

    rows = [
        {
            "period": "2026-09-20",
            "user_id": "u1",
            "model_id": TEST_CONFIG.default_model_id,
            "cost": 1.0,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "requests": 2,
        },
        {
            "period": "2026-09-20",
            "user_id": "u1",
            "model_id": "retired/model",
            "cost": 0.5,
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "requests": 1,
        },
    ]
    with (
        patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")),
        patch.object(
            usage,
            "usage_by_period",
            return_value={"granularity": "day", "periods": ["2026-09-20"], "rows": rows},
        ) as aggregate,
        patch.object(User, "list_all", return_value=[make_user("lachlan", "u1")]),
    ):
        response = _as_admin(app, "get", "/admin/api/usage?days=30")

    assert response.status_code == 200
    aggregate.assert_called_once_with(30)
    body = response.get_json()
    assert body["users"] == {"u1": "lachlan"}
    assert body["models"] == {
        TEST_CONFIG.default_model_id: get_model(TEST_CONFIG.default_model_id).display_name,
        "retired/model": "retired/model",
    }
    assert body["rows"] == rows


@pytest.mark.parametrize("days", ["", "12", "abc"])
def test_usage_data_only_serves_the_offered_ranges(app, days):
    with patch("flask_login.utils._get_user", return_value=make_user(ADMIN_USERNAME, "admin-id")):
        response = _as_admin(app, "get", f"/admin/api/usage?days={days}")

    assert response.status_code == 400
