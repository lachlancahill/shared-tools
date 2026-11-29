"""
Projects: a page for each one, and the API behind it and the sidebar.

A project's page is where a person does what the model does not: names it,
writes what it is for, puts files in and takes them out, and deletes it. The
conversations themselves run through the ordinary chat stream, which reads the
project off the conversation (routes/stream.py). See research/0052.

Every route here answers 404 for a project that is not the caller's, matching
the conversation routes: a prober learns nothing about which ids exist. File
paths get the same treatment as the conversation download route - refused and
missing are both 404, and nothing is served as anything but a download.
"""

import logging
import posixpath
import re

from flask import Blueprint, Response, abort, jsonify, render_template, request
from flask_login import current_user, login_required

from chat_kit import constants, tool_groups, uploads, workspace_files
from chat_kit.data import conversations, live, projects
from chat_kit.data.projects import ProjectLimitReached
from chat_kit.routes.chat import _content_disposition, docx_text_response

logger = logging.getLogger(__name__)

projects_bp = Blueprint("projects", __name__)

# The project's name becomes the export's folder and file name.
_UNSAFE_IN_FOLDER = re.compile(r"[^A-Za-z0-9._-]+")


@projects_bp.before_request
def _require_feature():
    """Without a sandbox and a bucket there is no workspace, so no project."""
    if not constants.PROJECTS_AVAILABLE:
        abort(404)


def _owned(project_id: str) -> projects.Project:
    project = projects.get_project(current_user.id, project_id)
    if project is None:
        abort(404)
    return project


@projects_bp.route("/projects/<project_id>")
@login_required
def page(project_id: str):
    """One project: its instructions, files and conversations, and delete."""
    project = _owned(project_id)
    return render_template(
        "project.html",
        project=project,
        notes_file=constants.PROJECT_NOTES_FILE,
        max_instructions=constants.MAX_PROJECT_INSTRUCTIONS_CHARS,
        max_upload_bytes=constants.MAX_ATTACHMENT_BYTES,
        max_total_upload_bytes=constants.MAX_TOTAL_ATTACHMENT_BYTES,
        username=current_user.username,
        is_admin=current_user.is_admin,
        available_tool_groups=[
            (name, *tool_groups.DETAILS[name])
            for name in tool_groups.available(current_user.username)
        ],
    )


@projects_bp.route("/api/projects")
@login_required
def list_projects():
    """Every project, for the sidebar. Capped at MAX_PROJECTS, so never paged."""
    return jsonify({"items": [p.as_json() for p in projects.list_projects(current_user.id)]})


@projects_bp.route("/api/projects", methods=["POST"])
@login_required
def create_project():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        abort(400, description="A name is required.")
    try:
        project = projects.create_project(current_user.id, name)
    except ProjectLimitReached as exc:
        abort(400, description=str(exc))
    return jsonify(project.as_json())


@projects_bp.route("/api/projects/<project_id>", methods=["PATCH"])
@login_required
def update_project(project_id: str):
    """
    Rename it or rewrite its instructions.

    New instructions reach the *next* conversation in the project: each one
    froze what it was told when it started (projects.context_for), the same rule
    a saved prompt follows, and the page says so.
    """
    payload = request.get_json(silent=True) or {}
    name = payload.get("name")
    instructions = payload.get("instructions")
    groups = None
    if "tool_groups" in payload:
        try:
            groups = tool_groups.validate(payload["tool_groups"], current_user.username)
        except ValueError as exc:
            abort(400, description=str(exc))
    project = projects.update_project(
        current_user.id,
        project_id,
        name=name if isinstance(name, str) else None,
        instructions=instructions if isinstance(instructions, str) else None,
        tool_groups=groups,
    )
    if project is None:
        abort(404)
    return jsonify(project.as_json())


@projects_bp.route("/api/projects/<project_id>", methods=["DELETE"])
@login_required
def delete_project(project_id: str):
    """
    Delete the project, every conversation in it, and every file.

    The page confirms by having the name typed; the server checks it too, so a
    stray request with only an id deletes nothing.
    """
    project = _owned(project_id)
    payload = request.get_json(silent=True) or {}
    if (payload.get("confirm") or "").strip() != project.name:
        abort(400, description="Type the project's name to delete it.")
    projects.delete_project(current_user.id, project_id)
    return jsonify({"status": "ok"})


@projects_bp.route("/api/projects/<project_id>/conversations")
@login_required
def list_project_conversations(project_id: str):
    """The project's conversations, newest first - the project page and the sidebar."""
    _owned(project_id)
    items = conversations.list_conversations(current_user.id, project_id=project_id)
    return jsonify(
        {
            "items": [
                {
                    "id": c.id,
                    "name": c.name,
                    "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                }
                for c in items
            ]
        }
    )


@projects_bp.route("/api/projects/<project_id>/files")
@login_required
def list_files(project_id: str):
    project = _owned(project_id)
    return jsonify({"items": workspace_files.list_files(project.workspace_id)})


@projects_bp.route("/api/projects/<project_id>/files", methods=["POST"])
@login_required
def upload_files(project_id: str):
    """
    Commit files the browser uploaded directly to GCS into the project.

    The same caps as an attachment, and the same naming (one path component,
    cleaned by `attachments.workspace_path`), because both end up in front of the
    same model. The sandbox picks them up on the first code call of the next
    turn, which re-reads the workspace (research/0026, 0069).
    """
    project = _owned(project_id)
    payload = request.get_json(silent=True) or {}
    entries = payload.get("files") or []
    if not entries:
        return jsonify({"error": "No files were sent."}), 400
    if len(entries) > constants.MAX_ATTACHMENTS:
        return (
            jsonify({"error": f"At most {constants.MAX_ATTACHMENTS} files at a time."}),
            400,
        )

    try:
        files = uploads.take(
            uploads.references(entries),
            user_id=current_user.id,
            workspace_id=project.workspace_id,
            stage_files=True,
            preview=False,
            strict=True,
        )
    except uploads.UploadError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        logger.exception("Could not commit project uploads for %s", project.id)
        return jsonify({"error": "Uploads are unavailable just now."}), 503

    return jsonify({"items": [{"path": file.path, "bytes": file.size} for file in files]})


def _blob_or_404(project: projects.Project, path: str):
    try:
        blob = workspace_files.get(project.workspace_id, path)
    except ValueError:
        logger.warning("Refused a project path outside %s: %r", project.id, path)
        abort(404)
    if blob is None:
        abort(404)
    return blob


@projects_bp.route("/api/projects/<project_id>/files/<path:path>")
@login_required
def download_file(project_id: str, path: str):
    """
    One file, as a download and never inline - see the conversation download
    route for why that is the whole defence (research/0025).
    """
    blob = _blob_or_404(_owned(project_id), path)
    return Response(
        workspace_files.stream(blob),
        mimetype="application/octet-stream",
        headers={
            "Content-Length": str(blob.size),
            "Content-Disposition": _content_disposition(posixpath.basename(path)),
            "Cache-Control": "private, no-store",
        },
    )


@projects_bp.route("/api/projects/<project_id>/docx-text/<path:path>")
@login_required
def docx_text(project_id: str, path: str):
    """A Word document as text for the viewer; see the conversation route (0074)."""
    return docx_text_response(_blob_or_404(_owned(project_id), path), path)


@projects_bp.route("/api/projects/<project_id>/files/<path:path>", methods=["DELETE"])
@login_required
def delete_file(project_id: str, path: str):
    """
    Delete one file. The sandbox notices on its next refresh and deletes its
    copy, rather than pushing it back (services/sandbox/workspace.py).
    """
    project = _owned(project_id)
    _blob_or_404(project, path)
    workspace_files.delete(project.workspace_id, path)
    return jsonify({"status": "ok"})


@projects_bp.route("/api/projects/<project_id>/tidy", methods=["POST"])
@login_required
def tidy_files(project_id: str):
    """
    Remove empty files and runtime caches, and say how many went.

    This is the deterministic half of the cleanup considered in research/0070:
    it never deletes anything that could be a source, a reading or an output.
    It refuses while a turn runs because the sandbox is the other writer.
    """
    project = _owned(project_id)
    if live.busy_in_project(project.id, ""):
        abort(409, description="A chat in this project is still working.")
    return jsonify({"removed": workspace_files.tidy(project.workspace_id)})


@projects_bp.route("/api/projects/<project_id>/export")
@login_required
def export(project_id: str):
    """The whole project folder as a zip, streamed - so a person can take it with them."""
    project = _owned(project_id)
    folder = _UNSAFE_IN_FOLDER.sub("_", project.name).strip("_") or "project"
    return Response(
        workspace_files.export_zip(project.workspace_id, folder),
        mimetype="application/zip",
        headers={
            "Content-Disposition": _content_disposition(f"{folder}.zip"),
            "Cache-Control": "private, no-store",
        },
    )
