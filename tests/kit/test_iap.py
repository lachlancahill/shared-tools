"""
IAP sign-in (shared-tools 0009): the header is the only identity an IAP app accepts.

These guard the door itself. A regression here either locks every user of an app out
or lets a cookie, a forged header or a disallowed address in, and nothing else in the
suite would notice, because the other tests sign in through the password mode.
"""

from dataclasses import replace
from unittest.mock import patch

import pytest

from chat_kit import config
from tests.kit.conftest import TEST_CONFIG

ALLOWED = "staff@example.com"
HEADER = "X-Goog-Authenticated-User-Email"


@pytest.fixture
def iap_app():
    from chat_kit.app import create_app

    application = create_app(replace(TEST_CONFIG, iap_allows=lambda email: email == ALLOWED))
    application.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    yield application
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


@pytest.fixture
def users():
    """User.from_iap without Firestore: every address it is asked for, made on sight."""
    from chat_kit.data.users import User

    made = []

    def from_iap(email):
        made.append(email)
        return User({"id": email, "username": email})

    with patch.object(User, "from_iap", side_effect=from_iap):
        yield made


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (f"accounts.google.com:{ALLOWED}", ALLOWED),
        ("accounts.google.com:Staff@Example.COM", ALLOWED),
        # Another issuer, no address, or an address that would be a Firestore path.
        (f"evil.example.com:{ALLOWED}", None),
        ("accounts.google.com:", None),
        (ALLOWED, None),
        ("accounts.google.com:a/b@example.com", None),
    ],
)
def test_header_parsing(header, expected):
    from chat_kit.app import iap_email

    assert iap_email(header) == expected


def test_allowed_user_is_signed_in_and_others_refused(iap_app, users):
    client = iap_app.test_client()

    assert client.get("/", headers={HEADER: f"accounts.google.com:{ALLOWED}"}).status_code == 200
    assert users == [ALLOWED]

    # Not on the app's list, or no header at all: refused outright, never sent to a login.
    for headers in ({HEADER: "accounts.google.com:stranger@example.com"}, {}):
        assert client.get("/", headers=headers).status_code == 403
        assert client.get("/api/csrf", headers=headers).status_code == 403
    assert users == [ALLOWED]


def test_a_session_never_names_the_user(iap_app, users):
    """A session naming someone is ignored: only the header counts."""
    client = iap_app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ALLOWED

    assert client.get("/api/csrf").status_code == 403
    assert users == []


def test_a_stray_remember_cookie_does_not_lock_the_user_out(iap_app, users):
    """
    Flask-Login reads a remember-me cookie in place of the request loader. A password
    app's (two apps run locally share localhost) must not stop the header being read.
    """
    client = iap_app.test_client()
    client.set_cookie("remember_token", "someone|signed-by-another-app")

    headers = {HEADER: f"accounts.google.com:{ALLOWED}"}
    assert client.get("/api/csrf", headers=headers).status_code == 200


def test_password_pages_are_absent(iap_app, users):
    client = iap_app.test_client()
    headers = {HEADER: f"accounts.google.com:{ALLOWED}"}
    for path in ("/signup", "/logout", "/change_password"):
        assert client.get(path, headers=headers).status_code == 404
    # The page goes to /login when IAP's sign-in lapses: back to where it was, never off-site.
    back = client.get("/login?next=/?c=abc", headers=headers)
    assert (back.status_code, back.location) == (302, "/?c=abc")


def test_first_visit_race_keeps_the_winners_document():
    """Two instances making the same user at once: the loser reads, never overwrites."""
    from google.api_core.exceptions import AlreadyExists

    from chat_kit.data.users import User

    winner = {"id": ALLOWED, "username": ALLOWED, "profile": "written by the winner"}
    with patch("chat_kit.data.users.get_db") as get_db:
        ref = get_db.return_value.collection.return_value.document.return_value
        ref.get.side_effect = [
            type("Missing", (), {"exists": False})(),
            type("Found", (), {"exists": True, "to_dict": lambda self: winner})(),
        ]
        ref.create.side_effect = AlreadyExists("made by the other instance")

        user = User.from_iap(ALLOWED)

    ref.set.assert_not_called()
    assert user.profile == "written by the winner"
