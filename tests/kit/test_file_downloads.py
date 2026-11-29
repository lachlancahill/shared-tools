"""
Handing a workspace file back to the user as a download.

Three things here fail quietly and are worth pinning. The path arrives from the
model and from a URL, so containment is the whole security story on the storage
side. The content type is the whole security story on the browser side - the
bytes were written by model-authored code and are served from the origin holding
the session cookie, so anything but `application/octet-stream` is stored XSS
waiting for someone to write an HTML file. And the hand-off queue on ToolContext
has to be per-conversation, because a shared default would put one user's
download in another user's timeline.

See research/0025.
"""

import io
from unittest.mock import patch

import pytest

from chat_kit import workspace_files
from chat_kit.data.conversations import Conversation
from chat_kit.data.users import User
from chat_kit.routes.chat import _content_disposition
from chat_kit.tools import ToolContext
from chat_kit.tools.share import share_file
from chat_kit.turn import _segment_text

CONVERSATION_ID = "conv-1"

# What get_conversation hands the owner. Outside a project, its own workspace.
OWNED = Conversation(
    id=CONVERSATION_ID, user_id="u1", name="c", system_prompt="", temperature=0.0, model_id="m"
)


class FakeBlob:
    """A stand-in for a GCS blob, complete enough to be streamed by the route."""

    def __init__(self, data: bytes = b"hello"):
        self._data = data
        self.size = len(data)

    def open(self, mode: str):
        return io.BytesIO(self._data)


def make_user(user_id: str = "u1") -> User:
    return User({"id": user_id, "username": "lachlan", "password": "x", "usage_cap": 0.0})


def context() -> ToolContext:
    return ToolContext(user_id="u1", username="lachlan", conversation_id=CONVERSATION_ID)


# --- Containment ---


@pytest.mark.parametrize(
    "path",
    [
        "../other/secret.csv",
        "reports/../../other/secret.csv",
        "..",
        "",
        ".",
    ],
)
def test_a_path_outside_the_workspace_is_refused(path):
    """
    Normalising and then checking containment is what catches the mixed forms.
    A prefix check on the raw string catches none of them, and GCS not resolving
    `..` itself is a property of the storage layer rather than one we hold.
    """
    with pytest.raises(ValueError):
        workspace_files.object_name(CONVERSATION_ID, path)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("report.xlsx", "workspaces/conv-1/report.xlsx"),
        ("out/chart.png", "workspaces/conv-1/out/chart.png"),
        # A leading slash means the workspace root, not the filesystem root -
        # the same reading `workspace.resolve` gives it in the sandbox, so a file
        # the model wrote to "/report.xlsx" is the one it finds here. That makes
        # "/etc/passwd" an ordinary missing file rather than an escape.
        ("/report.xlsx", "workspaces/conv-1/report.xlsx"),
        ("/etc/passwd", "workspaces/conv-1/etc/passwd"),
    ],
)
def test_a_path_inside_the_workspace_resolves(path, expected):
    assert workspace_files.object_name(CONVERSATION_ID, path) == expected


def test_a_conversation_id_that_is_not_an_identifier_is_refused():
    """The id becomes part of the object name, so it is the other half of the guard."""
    with pytest.raises(ValueError):
        workspace_files.object_name("../other", "report.xlsx")


def test_a_refused_path_raises_even_with_no_bucket_configured():
    """
    The check runs before the bucket is looked at, so it cannot be switched off
    by a deployment that has not set WORKSPACE_BUCKET.
    """
    with (
        patch.object(workspace_files.constants, "WORKSPACE_BUCKET", ""),
        pytest.raises(ValueError),
    ):
        workspace_files.get(CONVERSATION_ID, "../other/secret.csv")


# --- The route ---


def download(app, path: str = "report.xlsx", user_id: str = "u1"):
    return app.test_client().get(f"/api/conversations/{CONVERSATION_ID}/files/{path}")


def test_another_users_conversation_is_a_404(app):
    """Ownership is enforced before storage is touched at all."""
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=None),
        patch("chat_kit.routes.chat.workspace_files.get") as get_blob,
    ):
        response = download(app)

    assert response.status_code == 404
    assert not get_blob.called


def test_a_traversal_in_the_url_is_a_404_not_a_400(app):
    """
    Refused and missing answer the same way on purpose: a 400 on traversal tells
    a prober exactly where the boundary is.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=OWNED),
        patch("chat_kit.routes.chat.workspace_files.get", side_effect=ValueError("outside")),
    ):
        response = download(app)

    assert response.status_code == 404


def test_a_missing_file_is_a_404(app):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=OWNED),
        patch("chat_kit.routes.chat.workspace_files.get", return_value=None),
    ):
        response = download(app)

    assert response.status_code == 404


def test_an_anonymous_request_never_reaches_the_file(client):
    response = client.get(f"/api/conversations/{CONVERSATION_ID}/files/report.xlsx")

    assert response.status_code in (302, 401)


@pytest.mark.parametrize("path", ["report.xlsx", "page.html", "diagram.svg", "notes.txt"])
def test_every_file_is_served_as_an_attachment_of_unknown_type(app, path):
    """
    The one that matters. These bytes were written by model-authored code and are
    served from the origin that holds the session cookie, so an HTML or SVG file
    rendered inline would run script inside our own CSP as the logged-in user.
    Never sniffed, never inline - whatever the extension says.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=OWNED),
        patch("chat_kit.routes.chat.workspace_files.get", return_value=FakeBlob(b"<script>")),
    ):
        response = download(app, path)

    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["Content-Disposition"].startswith("attachment;")
    assert response.data == b"<script>"


def test_the_download_streams_rather_than_buffering(app):
    """
    A workspace may hold 500 MB against a 512 MiB container, so the body has to
    be a generator over chunks and the length has to be declared.
    """
    payload = b"x" * (workspace_files.CHUNK_BYTES * 2 + 7)
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=OWNED),
        patch("chat_kit.routes.chat.workspace_files.get", return_value=FakeBlob(payload)),
    ):
        response = download(app)

    assert response.headers["Content-Length"] == str(len(payload))
    assert response.data == payload


# --- The Content-Disposition header ---


def test_a_non_ascii_filename_survives_in_the_rfc_5987_form():
    header = _content_disposition("réponse finale.csv")

    assert "filename*=UTF-8''r%C3%A9ponse%20finale.csv" in header
    # And still carries an ASCII spelling for anything that ignores the above.
    assert 'filename="r?ponse finale.csv"' in header


def test_a_filename_cannot_inject_a_header():
    """
    The name comes from a path the model chose, so a newline in it would end the
    header and start another one.
    """
    header = _content_disposition('evil"\r\nX-Injected: 1.csv')

    assert "\r" not in header and "\n" not in header
    assert 'filename="evil__' in header


# --- The tool ---


def test_sharing_a_file_that_does_not_exist_says_what_to_do():
    """
    An error the model can act on: the likeliest cause is that it has not written
    the file yet, and the next likeliest is a path it can settle with list_files.
    """
    with patch("chat_kit.tools.share.workspace_files.get", return_value=None):
        result = share_file("report.xlsx", context())

    assert result.startswith("Error:")
    assert "list_files" in result


def test_sharing_a_file_queues_it_for_the_timeline():
    ctx = context()
    with patch("chat_kit.tools.share.workspace_files.get", return_value=FakeBlob(b"12345")):
        result = share_file("out/report.xlsx", ctx, description="Q3 revenue by region")

    assert ctx.shared == [
        {
            "type": "file",
            "name": "report.xlsx",
            "path": "out/report.xlsx",
            "bytes": 5,
            "description": "Q3 revenue by region",
        }
    ]
    # The model is told it has been handed over, so it describes the file rather
    # than also pasting its contents.
    assert "report.xlsx" in result
    assert "rather than pasting" in result


def test_a_refused_path_reaches_the_model_as_text():
    with patch(
        "chat_kit.tools.share.workspace_files.get", side_effect=ValueError("outside the workspace")
    ):
        result = share_file("../other/secret.csv", context())

    assert result.startswith("Error:")
    assert "outside the workspace" in result


def test_each_conversation_gets_its_own_hand_off_queue():
    """
    A shared default would put one conversation's download in another's timeline,
    and nothing would surface it but the wrong file appearing.
    """
    first, second = context(), context()
    first.shared.append({"type": "file", "name": "a.csv"})

    assert second.shared == []


# --- Storage ---


def test_a_file_segment_does_not_disturb_the_flattened_text():
    """
    `content` and `thinking` are derived from the segments on every turn, so a
    segment type with no `text` key would raise on the way to Firestore - after
    the answer had already been streamed and paid for.
    """
    segments = [
        {"type": "text", "text": "Here it is."},
        {"type": "file", "name": "report.xlsx", "path": "report.xlsx", "bytes": 5},
    ]

    assert _segment_text(segments, "text") == "Here it is."
    assert _segment_text(segments, "thinking") == ""


# --- Cleanup ---


def test_deleting_a_conversation_always_clears_its_workspace():
    """
    The delete used to be gated on `code_enabled`, which is a *setting* rather
    than a record of what happened: a conversation that ran code and then had the
    toggle switched off kept its files - and, now, its user's uploads - in the
    bucket forever. Leftover files are a privacy problem, not a tidiness one.
    """
    from types import SimpleNamespace

    from chat_kit.data import conversations

    stub = SimpleNamespace(id=CONVERSATION_ID, code_enabled=False)
    with (
        patch("chat_kit.data.conversations.get_conversation", return_value=stub),
        patch("chat_kit.data.conversations.get_db"),
        patch("chat_kit.data.conversations.live.stop") as stop_live,
        patch("chat_kit.data.conversations._delete_files") as delete_files,
    ):
        assert conversations.delete_conversation(CONVERSATION_ID, "u1") is True

    delete_files.assert_called_once_with(CONVERSATION_ID)
    # And a turn still running in it is told to stop (research/0044).
    stop_live.assert_called_once_with(CONVERSATION_ID)


def test_a_delete_takes_the_messages_with_it_in_one_call():
    """Firestore leaves a subcollection standing when its parent goes."""
    from types import SimpleNamespace

    from chat_kit.data import conversations

    with (
        patch(
            "chat_kit.data.conversations.get_conversation",
            return_value=SimpleNamespace(id=CONVERSATION_ID),
        ),
        patch("chat_kit.data.conversations.get_db") as get_db,
        patch("chat_kit.data.conversations.live.stop"),
        patch("chat_kit.data.conversations._delete_files"),
    ):
        conversations.delete_conversation(CONVERSATION_ID, "u1")

    db = get_db.return_value
    db.recursive_delete.assert_called_once_with(db.collection.return_value.document.return_value)
