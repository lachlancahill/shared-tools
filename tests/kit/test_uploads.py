"""Direct-to-GCS uploads: the session endpoint and the commit into a workspace."""

import uuid
from unittest.mock import patch

import pytest

from chat_kit import attachments, constants, uploads, workspace_files
from chat_kit.data.projects import Project


class FakeBlob:
    """The few parts of a GCS blob the upload path uses."""

    def __init__(self, name: str, size: int, data: bytes = b"", head: bytes = b""):
        self.name = name
        self.size = size
        self._data = data
        self._head = head
        self.downloads: list[tuple[int, int | None]] = []
        self.deleted = False

    def download_as_bytes(self, start: int = 0, end: int | None = None) -> bytes:
        self.downloads.append((start, end))
        return self._head if start or end is not None else self._data

    def delete(self) -> None:
        self.deleted = True


@pytest.fixture(autouse=True)
def workspace_bucket(monkeypatch):
    """These tests are the deployed direct-upload path, not the local inline one."""
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "test-bucket")


@pytest.fixture
def signed_in(client):
    """A logged-in client; the routes only need an id and a username."""
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "token"
    with patch("flask_login.utils._get_user") as get_user:
        user = get_user.return_value
        user.id = "u1"
        user.username = "sam"
        user.is_authenticated = True
        user.is_active = True
        user.is_anonymous = False
        user.is_over_cap = False
        user.get_id.return_value = "u1"
        yield client


# --- the session endpoint -------------------------------------------------


def test_a_session_is_named_from_the_user_and_a_uuid(signed_in):
    with (
        patch.object(workspace_files, "staged_bytes", return_value=0),
        patch.object(
            workspace_files, "create_upload_session", return_value="https://gcs/session"
        ) as create,
    ):
        response = signed_in.post(
            "/api/uploads",
            json={"name": "scan.pdf", "size": 1234},
            headers={"Origin": "http://localhost"},
        )

    body = response.get_json()
    assert response.status_code == 200
    assert body["mode"] == "direct"
    assert body["url"] == "https://gcs/session"
    assert uuid.UUID(body["upload_id"])
    assert create.call_args.args[:3] == ("u1", body["upload_id"], 1234)
    assert create.call_args.args[3] == "http://localhost"


def test_a_session_from_another_origin_is_refused(signed_in):
    with patch.object(workspace_files, "create_upload_session") as create:
        response = signed_in.post(
            "/api/uploads",
            json={"name": "scan.pdf", "size": 1},
            headers={"Origin": "https://evil.example"},
        )

    assert response.status_code == 400
    assert "origin" in response.get_json()["error"].lower()
    create.assert_not_called()


def test_a_file_over_the_cap_never_gets_a_session(signed_in):
    with patch.object(workspace_files, "create_upload_session") as create:
        response = signed_in.post(
            "/api/uploads",
            json={"name": "huge.pdf", "size": constants.MAX_ATTACHMENT_BYTES + 1},
        )

    assert response.status_code == 400
    assert "limit" in response.get_json()["error"]
    create.assert_not_called()


def test_a_user_with_too_much_staged_is_refused(signed_in):
    with (
        patch.object(workspace_files, "staged_bytes", return_value=constants.MAX_STAGED_BYTES),
        patch.object(workspace_files, "create_upload_session") as create,
    ):
        response = signed_in.post("/api/uploads", json={"name": "a.pdf", "size": 1})

    assert response.status_code == 400
    assert "waiting" in response.get_json()["error"]
    create.assert_not_called()


# --- committing an upload -------------------------------------------------


def test_take_moves_a_staged_file_into_the_workspace(monkeypatch):
    upload_id = str(uuid.uuid4())
    staged = FakeBlob(f"staging/u1/{upload_id}", 5, data=b"hello")
    kept = FakeBlob("workspaces/w1/uploads/notes.md", 5, data=b"hello")
    monkeypatch.setattr(workspace_files, "staging_blob", lambda *a: staged)
    monkeypatch.setattr(workspace_files, "workspace_bytes", lambda *a: 0)
    monkeypatch.setattr(workspace_files, "move_to_workspace", lambda *a: "uploads/notes.md")
    monkeypatch.setattr(workspace_files, "get", lambda *a: kept)

    [file] = uploads.take(
        [uploads.UploadRef("notes.md", upload_id=upload_id)],
        user_id="u1",
        workspace_id="w1",
        stage_files=True,
    )

    assert file.path == "uploads/notes.md"
    assert file.size == 5
    assert file.raw == b"hello"
    assert file.note == ""
    assert kept.downloads == [(0, None)]


def test_another_users_upload_is_a_note_not_a_failure(monkeypatch):
    monkeypatch.setattr(workspace_files, "staging_blob", lambda *a: None)
    monkeypatch.setattr(workspace_files, "workspace_bytes", lambda *a: 0)

    [file] = uploads.take(
        [uploads.UploadRef("notes.md", upload_id=str(uuid.uuid4()))],
        user_id="u1",
        workspace_id="w1",
        stage_files=True,
    )

    assert file.raw is None
    assert "did not arrive" in file.note
    rendered = attachments.render("", [file], conversation_id="c1").content
    assert "notes.md" in rendered
    assert "did not arrive" in rendered


def test_a_large_file_is_described_without_a_full_download(monkeypatch):
    upload_id = str(uuid.uuid4())
    size = constants.MAX_ATTACHMENT_PREVIEW_BYTES + 1
    head = b"%PDF-1.7\n"
    staged = FakeBlob(f"staging/u1/{upload_id}", size)
    kept = FakeBlob("workspaces/w1/uploads/scan.pdf", size, head=head)
    monkeypatch.setattr(workspace_files, "staging_blob", lambda *a: staged)
    monkeypatch.setattr(workspace_files, "workspace_bytes", lambda *a: 0)
    monkeypatch.setattr(workspace_files, "move_to_workspace", lambda *a: "uploads/scan.pdf")
    monkeypatch.setattr(workspace_files, "get", lambda *a: kept)

    [file] = uploads.take(
        [uploads.UploadRef("scan.pdf", upload_id=upload_id)],
        user_id="u1",
        workspace_id="w1",
        stage_files=True,
    )

    assert file.raw is None
    assert file.head == head
    assert file.path == "uploads/scan.pdf"
    assert kept.downloads == [(0, constants.ATTACHMENT_HEAD_BYTES - 1)]
    rendered = attachments.render("", [file], conversation_id="c1").content
    assert "too large to preview" in rendered
    assert "read_pdf" in rendered


def test_the_message_total_refuses_the_file_that_would_exceed_it(monkeypatch):
    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    first = FakeBlob(f"staging/u1/{first_id}", 150_000_000)
    second = FakeBlob(f"staging/u1/{second_id}", 60_000_000)
    monkeypatch.setattr(
        workspace_files,
        "staging_blob",
        lambda user, upload: first if upload == first_id else second,
    )
    monkeypatch.setattr(workspace_files, "workspace_bytes", lambda *a: 0)
    monkeypatch.setattr(workspace_files, "move_to_workspace", lambda *a: "uploads/x")
    monkeypatch.setattr(workspace_files, "get", lambda *a: first)
    monkeypatch.setattr(workspace_files, "discard", lambda blob: blob.delete())

    files = uploads.take(
        [
            uploads.UploadRef("one.pdf", upload_id=first_id),
            uploads.UploadRef("two.pdf", upload_id=second_id),
        ],
        user_id="u1",
        workspace_id="w1",
        stage_files=True,
    )

    assert "total" in files[1].note
    assert second.deleted is True


def test_a_full_workspace_is_a_note(monkeypatch):
    upload_id = str(uuid.uuid4())
    staged = FakeBlob(f"staging/u1/{upload_id}", 1)
    monkeypatch.setattr(workspace_files, "staging_blob", lambda *a: staged)
    monkeypatch.setattr(
        workspace_files, "workspace_bytes", lambda *a: constants.MAX_WORKSPACE_BYTES
    )
    monkeypatch.setattr(workspace_files, "discard", lambda blob: blob.delete())

    [file] = uploads.take(
        [uploads.UploadRef("a.txt", upload_id=upload_id)],
        user_id="u1",
        workspace_id="w1",
        stage_files=True,
    )

    assert "workspace is full" in file.note
    assert staged.deleted is True


# --- project files --------------------------------------------------------


def test_project_uploads_commit_staged_files(signed_in):
    project = Project(id="p1", user_id="u1", name="Sam's bakery")
    kept = attachments.UploadedFile(name="a.txt", size=3, path="uploads/a.txt")
    with (
        patch.object(constants, "PROJECTS_AVAILABLE", True),
        patch("chat_kit.routes.projects.projects.get_project", return_value=project),
        patch("chat_kit.routes.projects.uploads.take", return_value=[kept]) as take,
    ):
        response = signed_in.post(
            "/api/projects/p1/files",
            json={"files": [{"name": "a.txt", "upload_id": str(uuid.uuid4())}]},
        )

    assert response.status_code == 200
    assert response.get_json() == {"items": [{"path": "uploads/a.txt", "bytes": 3}]}
    assert take.call_args.kwargs["workspace_id"] == "project-p1"
    assert take.call_args.kwargs["strict"] is True


def test_a_project_upload_refusal_is_a_json_error(signed_in):
    project = Project(id="p1", user_id="u1", name="Sam's bakery")
    with (
        patch.object(constants, "PROJECTS_AVAILABLE", True),
        patch("chat_kit.routes.projects.projects.get_project", return_value=project),
        patch(
            "chat_kit.routes.projects.uploads.take",
            side_effect=uploads.UploadError("a.txt: the upload did not arrive"),
        ),
    ):
        response = signed_in.post(
            "/api/projects/p1/files",
            json={"files": [{"name": "a.txt", "upload_id": str(uuid.uuid4())}]},
        )

    assert response.status_code == 400
    assert "did not arrive" in response.get_json()["error"]
