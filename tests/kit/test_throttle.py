"""
Login and signup throttling (research/0045).

The property that matters most is the order: a locked-out login must be refused
*before* the password is checked, or a guesser past the limit still learns when
they hit the right one.
"""

from unittest.mock import patch

from google.cloud import firestore

from chat_kit.data import throttle


class FakeDocument:
    """One Firestore document in a dict, understanding only Increment."""

    def __init__(self, store: dict, key: str):
        self.store, self.key = store, key

    def get(self):
        data = self.store.get(self.key)
        snapshot = type("Snapshot", (), {})()
        snapshot.exists = data is not None
        snapshot.to_dict = lambda: dict(data or {})
        return snapshot

    def set(self, data: dict, merge: bool = False):
        current = self.store.setdefault(self.key, {})
        for field, value in data.items():
            if isinstance(value, firestore.Increment):
                current[field] = current.get(field, 0) + value.value
            else:
                current[field] = value


def fake_db(store: dict):
    db = patch("chat_kit.data.throttle.get_db").start()
    db.return_value.collection.return_value.document.side_effect = lambda key: FakeDocument(
        store, key
    )
    return db


def post_form(client, path: str, data: dict):
    """POST a form the way a browser does, CSRF token included."""
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return client.post(path, data=data, headers={"X-CSRF-Token": "token"})


def test_a_key_locks_at_the_limit_and_not_before():
    store: dict = {}
    fake_db(store)
    try:
        for _ in range(4):
            throttle.record_failure("login:someone", 900)
        assert not throttle.is_locked("login:someone", 5, 900)
        throttle.record_failure("login:someone", 900)
        assert throttle.is_locked("login:someone", 5, 900)
        # Another key is counted separately.
        assert not throttle.is_locked("login:someone-else", 5, 900)
    finally:
        patch.stopall()


def test_a_new_window_starts_from_zero():
    store: dict = {}
    fake_db(store)
    try:
        with patch("chat_kit.data.throttle.time.time", return_value=1_000.0):
            for _ in range(5):
                throttle.record_failure("signup", 900)
            assert throttle.is_locked("signup", 5, 900)
        with patch("chat_kit.data.throttle.time.time", return_value=1_000.0 + 900):
            assert not throttle.is_locked("signup", 5, 900)
    finally:
        patch.stopall()


def test_a_locked_login_is_refused_before_the_password_is_checked(client):
    with (
        patch("chat_kit.routes.auth.throttle.is_locked", return_value=True),
        patch("chat_kit.routes.auth.User.get_by_username") as lookup,
        patch("chat_kit.routes.auth.check_password_hash") as check,
    ):
        response = post_form(client, "/login", {"username": "lachlan", "password": "right"})

    assert response.status_code == 429
    lookup.assert_not_called()
    check.assert_not_called()


def test_a_wrong_password_is_counted_against_the_lowercased_name(client):
    with (
        patch("chat_kit.routes.auth.throttle.is_locked", return_value=False),
        patch("chat_kit.routes.auth.throttle.record_failure") as record,
        patch("chat_kit.routes.auth.User.get_by_username", return_value=None),
    ):
        post_form(client, "/login", {"username": " LachLan ", "password": "wrong"})

    record.assert_called_once()
    assert record.call_args.args[0] == "login:lachlan"


def test_a_wrong_invite_code_is_counted(client):
    with (
        patch("chat_kit.routes.auth.throttle.is_locked", return_value=False),
        patch("chat_kit.routes.auth.throttle.record_failure") as record,
        patch("chat_kit.routes.auth.User.get_by_username", return_value=None),
        patch("chat_kit.routes.auth.User.create") as create,
    ):
        post_form(
            client,
            "/signup",
            {"username": "new", "password": "x" * 12, "secret_key": "guess", "usage_cap": "5"},
        )

    record.assert_called_once()
    create.assert_not_called()


def test_a_locked_signup_creates_nothing_even_with_the_right_code(client):
    with (
        patch("chat_kit.routes.auth.throttle.is_locked", return_value=True),
        patch("chat_kit.routes.auth.User.create") as create,
    ):
        response = post_form(
            client,
            "/signup",
            {
                "username": "new",
                "password": "x" * 12,
                "secret_key": "test-invite-code",
                "usage_cap": "5",
            },
        )

    assert response.status_code == 429
    create.assert_not_called()
