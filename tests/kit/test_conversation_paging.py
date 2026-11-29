"""
Sidebar pagination.

The 2026-07-18 migration brought ~1500 conversations per user, so the sidebar
loads a page at a time. What matters is the cursor contract between the route
and the frontend: a full page must offer a cursor, a short page must end the
list, and a bad cursor must be rejected rather than silently ignored.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote

import pytest

from chat_kit import constants
from chat_kit.data.conversations import Conversation

BASE = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)


def make_conversations(count, start=BASE):
    """`count` conversations, newest first, one minute apart - as Firestore returns them."""
    return [
        Conversation(
            id=f"c{i}",
            user_id="u1",
            name=f"Conversation {i}",
            system_prompt="",
            temperature=0.0,
            model_id="anthropic/claude-sonnet-5-5",
            updated_at=start - timedelta(minutes=i),
        )
        for i in range(count)
    ]


@pytest.fixture
def logged_in(client):
    """A client whose requests pass login_required without touching Firestore."""
    with patch("flask_login.utils._get_user") as get_user:
        user = get_user.return_value
        user.id = "u1"
        user.is_authenticated = True
        user.is_active = True
        user.is_anonymous = False
        user.get_id.return_value = "u1"
        yield client


def test_full_page_offers_a_cursor_matching_the_last_row(logged_in):
    page = make_conversations(constants.CONVERSATION_PAGE_SIZE)

    with patch("chat_kit.data.conversations.list_conversations", return_value=page):
        body = logged_in.get("/api/conversations").get_json()

    assert len(body["items"]) == constants.CONVERSATION_PAGE_SIZE
    # The cursor is the last row's updated_at, so the next page continues from it.
    assert body["next_cursor"] == page[-1].updated_at.isoformat()


def test_short_page_ends_the_list(logged_in):
    """A partial page means there is nothing after it - the button must disappear."""
    with patch(
        "chat_kit.data.conversations.list_conversations", return_value=make_conversations(7)
    ):
        body = logged_in.get("/api/conversations").get_json()

    assert len(body["items"]) == 7
    assert body["next_cursor"] is None


def test_empty_page_ends_the_list(logged_in):
    with patch("chat_kit.data.conversations.list_conversations", return_value=[]):
        body = logged_in.get("/api/conversations").get_json()

    assert body["items"] == []
    assert body["next_cursor"] is None


@pytest.mark.parametrize(
    "cursor",
    [
        # What the frontend sends: encodeURIComponent turns "+" into "%2B".
        quote(BASE.isoformat(), safe=""),
        # What a hand-written request sends: the raw "+" decodes to a space.
        BASE.isoformat(),
    ],
)
def test_cursor_is_parsed_and_passed_through(logged_in, cursor):
    """The `before` parameter must reach the data layer as a datetime, not a string."""
    with patch("chat_kit.data.conversations.list_conversations", return_value=[]) as query:
        response = logged_in.get(f"/api/conversations?before={cursor}")

    assert response.status_code == 200
    assert query.call_args.kwargs["before"] == BASE


def test_unparseable_cursor_is_rejected(logged_in):
    """A bad cursor is a client bug; failing loudly beats silently serving page one."""
    with patch("chat_kit.data.conversations.list_conversations", return_value=[]) as query:
        response = logged_in.get("/api/conversations?before=not-a-timestamp")

    assert response.status_code == 400
    query.assert_not_called()
