"""
Authentication, CSRF, and cross-user access.

Ownership gets its own tests because the old code had two real holes here: it
handed out unfiltered Firestore document references, and one caller updated a
conversation by ID without ever checking who owned it.
"""

from unittest.mock import patch

import pytest
from flask import url_for


def test_login_redirect_target_resolves(app):
    """
    Regression: the old code redirected to url_for('static_version.inject_version'),
    which names a context processor rather than a route. Every login without a
    ?next= parameter raised BuildError and returned a 500.
    """
    with app.test_request_context():
        assert url_for("chat.index") == "/"


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ("/conversation/abc", "/conversation/abc"),
        # An absolute URL or protocol-relative URL would be an open redirect.
        ("https://evil.example.com/phish", "/"),
        ("//evil.example.com/phish", "/"),
        # Browsers read a backslash as a slash.
        ("/\\evil.example.com/phish", "/"),
        (None, "/"),
    ],
)
def test_next_parameter_only_follows_local_paths(app, candidate, expected):
    from chat_kit.routes.auth import _safe_next_url

    with app.test_request_context():
        assert _safe_next_url(candidate) == expected


@pytest.mark.parametrize("typed", ["lachlan", "LACHLAN", "Lachlan", "LaChLaN"])
def test_login_lookup_is_case_insensitive(typed):
    """
    However the name is typed, the lookup asks for the lowercase form.

    This is half of the invariant that makes logins case-insensitive; the other
    half is that User.create stores the lowercase form. Both are one .lower()
    call and neither is obvious, so a refactor could drop one and the only
    symptom would be a user who can no longer log in.
    """
    from chat_kit.data.users import User

    with patch("chat_kit.data.users.get_db") as get_db:
        where = get_db.return_value.collection.return_value.where
        where.return_value.limit.return_value.stream.return_value = []

        User.get_by_username(typed)

        assert where.call_args.kwargs["filter"].value == "lachlan"


def test_new_accounts_are_stored_lowercased():
    """
    The other half: a capitalised name must not reach Firestore as typed.

    Two legacy documents predate this rule (`Beau`, `Dirty`) and are unreachable
    at login as a result - the lookup always asks for the lowercase form, which
    their stored value does not match. See research/0008.
    """
    from chat_kit.data.users import User

    with patch("chat_kit.data.users.get_db") as get_db:
        user = User.create("MixedCase", "hash", 10.0)

        written = get_db.return_value.collection.return_value.document.return_value.set.call_args
        assert written.args[0]["username"] == "mixedcase"
        assert user.username == "mixedcase"


def test_protected_pages_redirect_anonymous_users(client):
    for path in ("/", "/api/conversations", "/settings"):
        response = client.get(path)
        assert response.status_code in (302, 401), path
        if response.status_code == 302:
            assert "/login" in response.headers["Location"], path


def test_state_changing_requests_require_csrf_token(client):
    """Without a token, a POST must be rejected before it reaches the view."""
    response = client.post("/api/chat", json={"message": "hello"})

    assert response.status_code == 400


def test_a_page_whose_session_has_gone_gets_a_new_token_and_carries_on(app):
    """
    A phone drops the session cookie and keeps the remembered sign-in, so the page is
    signed in with a token nothing matches. It could not send, or log out (0076 D2).
    """
    from tests.kit.test_live_turn import make_user

    client = app.test_client()
    stale = {"X-CSRF-Token": "from-a-session-that-is-gone"}
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.stream.conversations.get_conversation", return_value=None),
    ):
        refused = client.post("/api/chat/conv-1/stop", headers=stale)
        assert refused.status_code == 400 and refused.json["csrf"]
        token = client.get("/api/csrf").json["token"]
        retried = client.post("/api/chat/conv-1/stop", headers={"X-CSRF-Token": token})
        assert retried.status_code == 404
        logout = client.post("/logout", data={"csrf_token": "stale"})
        assert logout.status_code == 302 and "/login" in logout.headers["Location"]
    cookie = next(c for c in client._cookies.values() if c.key == "session")
    assert cookie.expires is not None


def test_a_script_that_is_signed_out_is_told_so(client):
    """Not redirected: it would read the login page as its answer."""
    assert client.get("/api/csrf").status_code == 401


def test_the_chat_page_reads_no_database(app):
    """
    The first Firestore read is most of a cold start (research/0076 D3), and one
    template or hook that asks who is signed in would bring it back unnoticed.
    """
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "u1"
    with (
        patch("chat_kit.data.firestore.get_db", side_effect=AssertionError("read")),
        patch("chat_kit.data.users.get_db", side_effect=AssertionError("read")),
    ):
        assert client.get("/").status_code == 200


def test_importing_the_app_does_not_import_firestore():
    """Nor an SDK: what boot imports is read off a lazily streamed image (0035, 0076 D3)."""
    import subprocess
    import sys

    script = (
        "import sys, chat_kit.app\n"
        "from chat_kit.app import create_app\n"
        "from tests.kit.conftest import TEST_CONFIG\n"
        "create_app(TEST_CONFIG)\n"
        "print([m for m in ('google.cloud.firestore', 'grpc', 'openai', 'anthropic',"
        " 'google.api_core') if m in sys.modules])"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.stdout.strip().splitlines()[-1] == "[]", result.stderr


def test_a_database_call_does_not_wait_for_an_sdk_being_imported():
    """Prewarming imports the SDKs while the page's first call reads the database."""
    import threading

    from chat_kit import lazy

    used = threading.Event()
    with lazy._sdk_lock:
        threading.Thread(target=lambda: (lazy.firestore.Increment, used.set())).start()
        assert used.wait(10)


def test_get_conversation_refuses_another_users_conversation():
    """Ownership is enforced in the data layer, not left to each caller."""
    from chat_kit.data import conversations

    with patch("chat_kit.data.conversations.get_db") as get_db:
        doc = get_db.return_value.collection.return_value.document.return_value.get.return_value
        doc.exists = True
        doc.to_dict.return_value = {"id": "conv-1", "user_id": "owner", "name": "Theirs"}

        assert conversations.get_conversation("conv-1", "owner") is not None
        assert conversations.get_conversation("conv-1", "attacker") is None


def test_renaming_another_users_conversation_is_a_404_and_writes_nothing(app):
    """
    update_conversation_settings takes a Conversation, which only its owner can
    get - so the route must resolve one first, and a stranger never reaches it.
    """
    from chat_kit.data.users import User

    attacker = User({"id": "attacker", "username": "a", "password": "x"})
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"

    with (
        patch("flask_login.utils._get_user", return_value=attacker),
        patch("chat_kit.data.conversations.get_conversation", return_value=None),
        patch("chat_kit.data.conversations.update_conversation_settings") as update,
    ):
        response = client.patch(
            "/api/conversations/conv-1", json={"name": "Pwned"}, headers={"X-CSRF-Token": "token"}
        )

    assert response.status_code == 404
    update.assert_not_called()


def test_delete_refuses_another_users_conversation():
    from chat_kit.data import conversations

    with patch("chat_kit.data.conversations.get_conversation", return_value=None):
        assert conversations.delete_conversation("conv-1", "attacker") is False


def test_rename_cannot_write_arbitrary_fields():
    """
    Only the named fields are writable.

    The old endpoint passed a caller-supplied dict straight into Firestore,
    which allowed rewriting `user_id` and handing a conversation to someone else.
    """
    from chat_kit.data import conversations

    stub = conversations.Conversation(
        id="conv-1",
        user_id="owner",
        name="Original",
        system_prompt="",
        temperature=0.0,
        model_id="x",
    )

    with patch("chat_kit.data.conversations.get_db") as get_db:
        conversations.update_conversation_settings(stub, name="Renamed")

        update = get_db.return_value.collection.return_value.document.return_value.update
        written = update.call_args.args[0]
        # Renaming also cancels automatic naming; neither grants arbitrary writes.
        assert set(written) <= {"name", "updated_at", "title_state"}
        assert "user_id" not in written


def test_session_cookie_secure_flag_follows_the_deployment(app):
    """
    The Secure flag must match whether we actually serve HTTPS.

    Set unconditionally, a browser refuses to store the session cookie over
    plain HTTP, so local development silently loses the session and every POST
    fails its CSRF check. Cloud Run always sets K_SERVICE and always serves
    HTTPS, so that is the signal.
    """
    from chat_kit import constants

    assert app.config["SESSION_COOKIE_SECURE"] is constants.IS_HTTPS_DEPLOYMENT
    # The remember-me cookie is long-lived, so it must not be laxer.
    assert app.config["REMEMBER_COOKIE_SECURE"] is constants.IS_HTTPS_DEPLOYMENT
    assert app.config["REMEMBER_COOKIE_HTTPONLY"] is True
