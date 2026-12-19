"""
Projects (research/0052): what they must never do as much as what they do.

The properties worth pinning:

* **A conversation outside a project is untouched** - the same prompt byte for
  byte, its own workspace. Projects are available to everyone and must cost the
  people not using them nothing.
* **A project conversation is told about its project once**, from the snapshot
  it took at its start, and that snapshot says how fresh it is.
* **Deleting a project deletes everything**, conversations first and the project
  last, and a storage failure stops it rather than being logged and forgotten.
* **The guards a turn passes**: a model without tools, a second turn while one is
  running, and a project that is not yours.
"""

import io
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from chat_kit import constants, workspace_files
from chat_kit.data import live, projects
from chat_kit.data.conversations import Conversation
from chat_kit.prompt import build_system_prompt

CONTEXT = {
    "name": "Sam's bakery",
    "instructions": "Sales sheets are the source of truth.",
    "notes": "# Sam's bakery\n\n- data/sales.parquet: 42 months",
    "notes_truncated": False,
    "taken_at": datetime(2026, 10, 26, 9, 30, tzinfo=UTC),
}


# --- The prompt ---


def test_a_conversation_outside_a_project_gets_exactly_the_old_prompt():
    """No project layer, and nothing about projects anywhere in it."""
    plain = build_system_prompt("Be brief.", code_enabled=True, skills=["attachments"])

    assert plain == build_system_prompt(
        "Be brief.", code_enabled=True, skills=["attachments"], project=None
    )
    assert "# This conversation's project" not in plain
    assert constants.PROJECT_NOTES_FILE not in plain


def test_a_project_conversation_is_told_its_instructions_and_notes():
    prompt = build_system_prompt("Be brief.", code_enabled=True, project=CONTEXT)

    assert "Sam's bakery" in prompt
    assert "Sales sheets are the source of truth." in prompt
    assert "data/sales.parquet: 42 months" in prompt
    # The snapshot says when it was taken, so the model knows the file may be newer.
    assert "26 October 2026, 09:30 UTC" in prompt
    # The layer sits after the code manual and before the user's own half.
    assert prompt.index("# The code environment") < prompt.index("# This conversation's project")
    assert prompt.index("# This conversation's project") < prompt.index("# Your instructions")


def test_a_project_with_no_notes_yet_is_told_to_start_them():
    prompt = build_system_prompt("", code_enabled=True, project={**CONTEXT, "notes": ""})

    assert f"There is no {constants.PROJECT_NOTES_FILE} yet" in prompt


def test_cut_notes_say_they_were_cut():
    prompt = build_system_prompt(
        "", code_enabled=True, project={**CONTEXT, "notes_truncated": True}
    )

    assert "Shorten it into an index" in prompt


def test_a_project_is_told_what_the_user_sees_and_where_scratch_goes():
    """The tree is visible, the PDF cache is the app's, and scratch is not the tree."""
    prompt = build_system_prompt("", code_enabled=True, project=CONTEXT)

    assert "The workspace the user sees" in prompt
    assert "`documents/` is the app's" in prompt
    assert "Put throwaway files in `/tmp`" in prompt
    assert "Keep it a map, not a log" in prompt
    # The tidy stays; reporting it at the end of every answer does not (0074).
    assert "Do not report routine tidying in your reply" in prompt
    assert "Say what you removed" not in prompt


# --- The workspace ---


def _conversation(**fields):
    return Conversation(
        id="conv-1",
        user_id="u1",
        name="c",
        system_prompt="",
        temperature=0.0,
        model_id="m",
        **fields,
    )


def test_a_conversation_is_its_own_workspace_unless_it_is_in_a_project():
    assert _conversation().workspace_id == "conv-1"
    assert _conversation(project_id="p1").workspace_id == "project-p1"


def test_notes_are_read_only_as_far_as_the_cap(monkeypatch):
    """A PROJECT.md grown to megabytes costs no more than a short one."""
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "b")
    blob = MagicMock(size=10_000_000)
    blob.download_as_bytes.return_value = b"x" * 400
    with patch.object(workspace_files, "bucket") as bucket:
        bucket.return_value.get_blob.return_value = blob
        text, cut = workspace_files.read_text("project-p1", "PROJECT.md", 100)

    assert blob.download_as_bytes.call_args.kwargs["end"] == 400
    assert text == "x" * 100
    assert cut is True


def _blob(name, size=1, updated=None):
    blob = MagicMock()
    blob.name = name
    blob.size = size
    blob.updated = updated
    return blob


def test_the_pdf_cache_is_not_listed_as_a_project_file(monkeypatch):
    """The app's page cache is not the project's, and one file per page would drown it."""
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "b")
    root = "workspaces/project-p1/"
    blobs = [
        _blob(root + "PROJECT.md"),
        _blob(root + "uploads/report.pdf"),
        _blob(root + f"{constants.PDF_CACHE_FOLDER}/report-abc/pages/0001.txt", 0),
        _blob(root + f"{constants.PDF_CACHE_FOLDER}/report-abc/manifest.json"),
    ]
    with patch.object(workspace_files, "bucket") as bucket:
        bucket.return_value.list_blobs.return_value = blobs
        items = workspace_files.list_files("project-p1")

    assert [item["path"] for item in items] == ["PROJECT.md", "uploads/report.pdf"]


def test_tidy_removes_only_empty_files_and_caches(monkeypatch):
    """A tidy never touches the user's uploads or the PDF cache."""
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "b")
    root = "workspaces/project-p1/"
    blobs = {
        path: _blob(root + path, size)
        for path, size in {
            "PROJECT.md": 10,
            "empty.txt": 0,
            "uploads/empty.txt": 0,
            f"{constants.PDF_CACHE_FOLDER}/report-abc/pages/0001.txt": 0,
            "notes/__pycache__/build.cpython-313.pyc": 100,
            "notes/.DS_Store": 10,
            "notes/build.py": 100,
        }.items()
    }
    with patch.object(workspace_files, "bucket") as bucket:
        bucket.return_value.list_blobs.return_value = list(blobs.values())
        removed = workspace_files.tidy("project-p1")

    assert removed == 3
    assert [path for path, blob in blobs.items() if blob.delete.called] == [
        "empty.txt",
        "notes/__pycache__/build.cpython-313.pyc",
        "notes/.DS_Store",
    ]


def test_the_export_is_a_zip_of_every_file(monkeypatch):
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "b")

    def blob(name, data):
        item = MagicMock()
        item.name = f"workspaces/project-p1/{name}"
        item.open.return_value.__enter__.return_value = io.BytesIO(data)
        return item

    blobs = [blob("PROJECT.md", b"# notes"), blob("uploads/h.xlsx", b"\x00\x01" * 1000)]
    with patch.object(workspace_files, "bucket") as bucket:
        bucket.return_value.list_blobs.return_value = blobs
        archive = b"".join(workspace_files.export_zip("project-p1", "Sams_bakery"))

    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        assert sorted(opened.namelist()) == [
            "Sams_bakery/PROJECT.md",
            "Sams_bakery/uploads/h.xlsx",
        ]
        assert opened.read("Sams_bakery/uploads/h.xlsx") == b"\x00\x01" * 1000


# --- Deleting ---


def test_deleting_a_project_deletes_its_chats_then_files_then_itself():
    order = []
    project = projects.Project(id="p1", user_id="u1", name="P")
    chats = [_conversation(project_id="p1"), _conversation(project_id="p1")]
    collection = MagicMock()
    collection.document.return_value.delete.side_effect = lambda: order.append("project")

    with (
        patch.object(projects, "get_project", return_value=project),
        patch.object(projects.conversations, "list_conversations", return_value=chats) as listed,
        patch.object(
            projects.conversations,
            "delete_conversation",
            side_effect=lambda cid, uid: order.append("chat"),
        ),
        patch.object(
            projects.workspace_files,
            "delete_workspace",
            side_effect=lambda wid: order.append(f"files:{wid}") or 3,
        ),
        patch.object(projects, "_collection", return_value=collection),
    ):
        assert projects.delete_project("u1", "p1") is True

    assert listed.call_args.kwargs == {"project_id": "p1", "limit": None}
    assert order == ["chat", "chat", "files:project-p1", "project"]


def test_a_project_whose_files_could_not_be_deleted_is_not_forgotten():
    project = projects.Project(id="p1", user_id="u1", name="P")
    collection = MagicMock()

    with (
        patch.object(projects, "get_project", return_value=project),
        patch.object(projects.conversations, "list_conversations", return_value=[]),
        patch.object(projects.workspace_files, "delete_workspace", side_effect=RuntimeError("503")),
        patch.object(projects, "_collection", return_value=collection),
        pytest.raises(RuntimeError),
    ):
        projects.delete_project("u1", "p1")

    collection.document.return_value.delete.assert_not_called()


# --- One turn per project ---


def _live_record(record_id, updated_at):
    record = MagicMock()
    record.id = record_id
    record.to_dict.return_value = {"project_id": "p1", "updated_at": updated_at}
    return record


@pytest.mark.parametrize(
    ("record_id", "age", "busy"),
    [
        ("other-chat", timedelta(seconds=5), True),
        ("this-chat", timedelta(seconds=5), False),
        # An instance that died mid-turn must not lock the project for good.
        ("other-chat", timedelta(hours=2), False),
    ],
)
def test_a_project_is_busy_only_with_another_live_turn(record_id, age, busy):
    with patch.object(live, "get_db") as db:
        query = db.return_value.collection.return_value.where.return_value
        query.stream.return_value = [_live_record(record_id, datetime.now(UTC) - age)]

        assert live.busy_in_project("p1", "this-chat") is busy


# --- Routes ---


@pytest.fixture
def signed_in(client, monkeypatch):
    """A signed-in client whose state-changing requests carry a valid CSRF token."""
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "token"
    monkeypatch.setattr(constants, "PROJECTS_AVAILABLE", True)
    monkeypatch.setattr(constants, "SANDBOX_BASE_URL", "http://sandbox.test")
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


PROJECT = projects.Project(id="p1", user_id="u1", name="Sam's bakery")


def _chat(client, model_id, **extra):
    response = client.post(
        "/api/chat",
        json={"message": "hi", "model_id": model_id, "project_id": "p1", **extra},
    )
    return response.get_data(as_text=True)


def _model(supports_tools):
    model = MagicMock(supports_tools=supports_tools, display_name="Some Model", id="m")
    model.default_effort = ""
    return model


def test_a_project_chat_refuses_a_model_that_cannot_use_tools(signed_in):
    with (
        patch("chat_kit.routes.stream.projects.get_project", return_value=PROJECT),
        patch("chat_kit.routes.stream.get_model", return_value=_model(False)),
        patch("chat_kit.routes.stream.conversations.create_conversation") as create,
    ):
        body = _chat(signed_in, "m")

    assert "cannot use tools" in body
    create.assert_not_called()


def test_a_second_turn_in_a_busy_project_is_refused(signed_in):
    with (
        patch("chat_kit.routes.stream.projects.get_project", return_value=PROJECT),
        patch("chat_kit.routes.stream.get_model", return_value=_model(True)),
        patch("chat_kit.routes.stream.live.busy_in_project", return_value=True),
        patch("chat_kit.routes.stream.conversations.create_conversation") as create,
    ):
        body = _chat(signed_in, "m")

    assert "still working" in body
    create.assert_not_called()


def test_someone_elses_project_is_not_found(signed_in):
    with (
        patch("chat_kit.routes.stream.projects.get_project", return_value=None),
        patch("chat_kit.routes.stream.get_model", return_value=_model(True)),
        patch("chat_kit.routes.stream.conversations.create_conversation") as create,
    ):
        body = _chat(signed_in, "m")

    assert "Project not found" in body
    create.assert_not_called()


def test_a_project_is_deleted_only_with_its_name_typed(signed_in):
    with (
        patch("chat_kit.routes.projects.projects.get_project", return_value=PROJECT),
        patch("chat_kit.routes.projects.projects.delete_project") as delete,
    ):
        refused = signed_in.delete("/api/projects/p1", json={"confirm": "sam's bakery"})
        accepted = signed_in.delete("/api/projects/p1", json={"confirm": "Sam's bakery"})

    assert refused.status_code == 400
    assert accepted.status_code == 200
    delete.assert_called_once_with("u1", "p1")


def test_tidy_is_refused_while_a_turn_is_running(signed_in):
    with (
        patch("chat_kit.routes.projects.projects.get_project", return_value=PROJECT),
        patch("chat_kit.routes.projects.live.busy_in_project", return_value=True),
        patch("chat_kit.routes.projects.workspace_files.tidy") as tidy,
    ):
        response = signed_in.post("/api/projects/p1/tidy")

    assert response.status_code == 409
    tidy.assert_not_called()


def test_tidy_returns_what_it_removed(signed_in):
    with (
        patch("chat_kit.routes.projects.projects.get_project", return_value=PROJECT),
        patch("chat_kit.routes.projects.live.busy_in_project", return_value=False),
        patch("chat_kit.routes.projects.workspace_files.tidy", return_value=3) as tidy,
    ):
        response = signed_in.post("/api/projects/p1/tidy")

    assert response.status_code == 200
    assert response.get_json() == {"removed": 3}
    tidy.assert_called_once_with("project-p1")


@pytest.mark.parametrize("path", ["../conv-2/secret.csv", "..%2F..%2Fother/x"])
def test_a_project_file_outside_the_workspace_is_a_404(signed_in, monkeypatch, path):
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "b")
    with patch("chat_kit.routes.projects.projects.get_project", return_value=PROJECT):
        response = signed_in.get(f"/api/projects/p1/files/{path}")

    assert response.status_code == 404


def test_projects_do_not_exist_without_a_sandbox(signed_in, monkeypatch):
    monkeypatch.setattr(constants, "PROJECTS_AVAILABLE", False)

    assert signed_in.get("/api/projects").status_code == 404


def test_the_project_page_renders(signed_in):
    with patch("chat_kit.routes.projects.projects.get_project", return_value=PROJECT):
        page = signed_in.get("/projects/p1")

    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Sam&#39;s bakery" in body
    assert 'href="/?p=p1"' in body


def test_the_chat_page_offers_projects_only_when_they_exist(signed_in, monkeypatch):
    signed_in_user = signed_in  # the fixture's user has no stored settings
    with patch("flask_login.utils._get_user") as get_user:
        user = get_user.return_value
        user.id = "u1"
        user.is_authenticated = True
        user.last_model_id = None
        user.last_temperature = None
        user.last_system_prompt = None
        user.last_efforts = {}
        user.is_admin = False
        user.usage_cap = 10.0
        user.estimated_cost = 0.0
        user.usage_percentage = 0
        user.username = "sam"
        with_projects = signed_in_user.get("/").get_data(as_text=True)
        monkeypatch.setattr(constants, "PROJECTS_AVAILABLE", False)
        without = signed_in_user.get("/").get_data(as_text=True)

    assert 'id="project-list"' in with_projects
    assert '"supports_tools": true' in with_projects
    assert 'id="project-list"' not in without
