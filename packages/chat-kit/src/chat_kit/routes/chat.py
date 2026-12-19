"""
The chat page and the conversation management endpoints.

Generation itself lives in turn.py; everything here is ordinary
request/response.
"""

import logging
import posixpath
import re
from datetime import datetime
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required

from chat_kit import (
    config,
    constants,
    docx_export,
    images,
    legal,
    naming,
    skills,
    tool_groups,
    transcription,
    workspace_files,
)
from chat_kit.data import conversations, live, projects, prompts
from chat_kit.data.users import User
from chat_kit.llm import AVAILABLE_MODELS, generate_title, get_model
from chat_kit.llm.models import ModelSpec
from chat_kit.prompt import build_system_prompt
from chat_kit.tools import display_table, tools_for
from chat_kit.turn import context_room, estimate_tokens, message_chars, offered

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)


def _model_summary(model: ModelSpec) -> dict:
    """What the composer needs to know about one model (static/js/composer.js)."""
    return {
        "id": model.id,
        "name": model.display_name,
        "blurb": model.blurb,
        "featured": model.featured,
        "prompt_price": model.prompt_price_per_mtok,
        "completion_price": model.completion_price_per_mtok,
        "supports_temperature": model.supports_temperature,
        # Whether an attached image reaches the model or only its filename does.
        "supports_images": model.supports_images,
        # A project's files are reached through tools, so a model without them
        # cannot be picked in a project chat.
        "supports_tools": model.supports_tools,
        "efforts": model.supported_efforts,
        # What choosing no effort actually sends. "" where nothing is sent and the
        # provider decides.
        "default_effort": model.default_effort,
        # What the context meter fills against (turn.context_room).
        "context_room": context_room(model),
    }


def index():
    """
    The chat page, which reads no database (research/0035, 0076 D3).

    On a cold instance the first Firestore read is most of the wait, so the page is
    drawn from what is in the image and asks `/api/bootstrap` for the rest. The
    signed session cookie is enough to draw an empty page: every route that returns
    anyone's data still loads the user. `current_user` is asked only when the session
    holds nobody, which is how Flask-Login restores a remembered sign-in. An IAP app's
    session names nobody (shared-tools 0009), so there the header is always asked.
    """
    session_names_someone = config.current().iap_allows is None and "_user_id" in session
    if not session_names_someone and not current_user.is_authenticated:
        return current_app.login_manager.unauthorized()
    return render_template(
        "index.html",
        # One block of JSON the composer starts from, the same for everybody.
        settings={
            "models": [_model_summary(model) for model in AVAILABLE_MODELS],
            "builtin_system_prompt": config.current().default_system_prompt,
            # Whether to offer the code environment at all. Hidden rather than
            # disabled when no sandbox service is configured, because a toggle that
            # cannot do anything is worse than no toggle.
            "code_available": bool(constants.SANDBOX_BASE_URL),
            # Every conversation has it, as in a project (shared-tools 0016 D5).
            "code_always": config.current().code_always and bool(constants.SANDBOX_BASE_URL),
            # The microphone, which needs the transcription provider's key.
            "dictation_available": transcription.available(),
            # The app's own tools' names on the page, and what to call a skill a chat
            # was started with (shared-tools 0010).
            "tool_display": display_table(),
            "theme": config.current().theme,
            "skill_titles": {skill.name: skill.title or skill.name for skill in skills.SKILLS},
            # The app's own page module, at its hashed address (shared-tools 0016).
            "page_module": url_for("app_static", filename=config.current().page_module)
            if config.current().page_module
            else "",
            **_new_chat_settings(None),
        },
        # Projects need the sandbox and the bucket (research/0052). Without
        # them the sidebar's Projects group is not drawn at all.
        projects_available=constants.PROJECTS_AVAILABLE,
    )


def _new_chat_settings(user: User | None) -> dict:
    """What a new chat starts with: where this user left off, or the defaults."""
    temperature = user.last_temperature if user else None
    system_prompt = user.last_system_prompt if user else None
    return {
        # Resolved through get_model, not used raw: a user whose last model has
        # since been retired must open on its successor, or the default.
        "model_id": get_model((user.last_model_id if user else "") or "").id,
        # The effort last sent on each model; the composer picks the one for the
        # model a chat opens on, or is switched to.
        "efforts": user.last_efforts if user else {},
        "temperature": constants.DEFAULT_TEMPERATURE if temperature is None else temperature,
        # What a new chat's prompt starts as; what "Default" restores is always the
        # built-in. They differ once a user has written their own.
        "system_prompt": config.current().default_system_prompt
        if system_prompt is None
        else system_prompt,
    }


@chat_bp.route("/api/bootstrap")
@login_required
def bootstrap():
    """Everything the page shows that is this user's, in one round trip."""
    user = current_user
    return jsonify(
        {
            "username": user.username,
            # Only decides whether the nav link shows; admin_required is what
            # actually protects the console.
            "is_admin": user.is_admin,
            "usage_cap": user.usage_cap,
            "total_cost": user.estimated_cost,
            "usage_percentage": user.usage_percentage,
            "settings": _new_chat_settings(user),
            "prompts": [prompt.as_json() for prompt in prompts.list_prompts(user.id)],
            "conversations": _conversation_page(user.id),
            "projects": (
                [project.as_json() for project in projects.list_projects(user.id)]
                if constants.PROJECTS_AVAILABLE
                else []
            ),
        }
    )


@chat_bp.put("/api/model")
@login_required
def choose_model():
    """Save an offered model for this person, and for their open chat if named."""
    payload = request.get_json(silent=True)
    model_id = payload.get("model_id") if isinstance(payload, dict) else None
    if not isinstance(model_id, str) or (model := get_model(model_id)).id != model_id:
        abort(400, description="Choose a model from the picker.")

    user_id = current_user.id
    conversation_id = payload.get("conversation_id")
    conversation = None
    if conversation_id is not None:
        if not isinstance(conversation_id, str) or not conversation_id or "/" in conversation_id:
            abort(400, description="Invalid conversation id.")
        conversation = conversations.get_conversation(conversation_id, user_id)
        if conversation is None:
            abort(404)
        if conversation.project_id and not model.supports_tools:
            abort(400, description="A project needs a model that can use tools.")

    conversations.save_model_choice(user_id, model, conversation)
    return jsonify({"model_id": model.id})


def _parse_cursor(raw: str) -> datetime | None:
    """
    Parse a pagination cursor, or None if it is not a timestamp.

    Tries the value as given first. An unencoded "+00:00" offset arrives as
    " 00:00" - "+" means space in a query string - so a failure is retried with
    that undone. The frontend encodes correctly; this only spares hand-written
    requests a confusing 400.
    """
    for candidate in (raw, raw.replace(" ", "+", 1)):
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            continue
    return None


@chat_bp.route("/api/conversations")
@login_required
def list_conversations():
    """
    One page of the sidebar list, newest first.

    `?before=<ISO 8601>` continues from a previous page; the client passes back
    the `next_cursor` it was given. `next_cursor` is null on the last page.
    """
    before = None
    raw_cursor = request.args.get("before")
    if raw_cursor:
        before = _parse_cursor(raw_cursor)
        if before is None:
            abort(400, "before must be an ISO 8601 timestamp")

    return jsonify(_conversation_page(current_user.id, before))


def _conversation_page(user_id: str, before: datetime | None = None) -> dict:
    page = conversations.list_conversations(user_id, before=before)
    # A full page implies there may be more; an empty or short one is the end.
    last = page[-1].updated_at if len(page) == constants.CONVERSATION_PAGE_SIZE else None
    return {
        "items": [{"id": c.id, "name": c.name} for c in page],
        "next_cursor": last.isoformat() if last else None,
    }


@chat_bp.route("/api/conversations/names")
@login_required
def conversation_names():
    """
    Every conversation's id, name and project, for the sidebar's search.

    The browser fetches it the first time the search box is focused, keeps it
    until the list changes, and filters it as the
    user types; see conversations.list_names for why the filtering is not here.
    """
    return jsonify({"items": conversations.list_names(current_user.id)})


@chat_bp.route("/api/conversations/<conversation_id>")
@login_required
def get_conversation(conversation_id: str):
    """One conversation's settings and full message history."""
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)

    messages = conversations.get_messages(conversation_id)
    groups = tool_groups.enabled(conversation.tool_groups, current_user.username)
    # Checked again after the page is drawn: the first check after the NZ law service
    # has been idle waits for it to load the corpus, and opening a chat waited 18
    # seconds for that when the corpus was in this process (research/0063).
    if legal.checks_answers(groups):
        checking = {"type": "citation_check", "status": "checking", "citations": []}
        messages = [
            {**m, "segments": legal.checked_segments(m, checking)}
            if m["role"] == "assistant"
            else m
            for m in messages
        ]
    # The size of what the next turn starts from, for the context meter: the
    # same estimate `fits_context` refuses on, so a full meter is a refusal.
    system_prompt = build_system_prompt(
        conversation.system_prompt,
        code_enabled=conversation.code_enabled,
        skills=conversation.skills,
        project=conversation.project_context,
        tool_groups=groups,
        profile=current_user.profile,
        user_id=current_user.id,
    )
    # Counted as the model is sent it, replayed tool work included (research/0074).
    tools = offered(get_model(conversation.model_id), tools_for(conversation.code_enabled))
    replayed = conversations.replay_all([(m["id"], m) for m in messages], tools)
    context_chars = len(system_prompt) + sum(
        message_chars(turn) for turns in replayed for turn in turns
    )
    return jsonify(
        {
            "id": conversation.id,
            "name": conversation.name,
            "title_pending": conversation.title_state == "pending",
            "system_prompt": conversation.system_prompt,
            "temperature": conversation.temperature,
            # Resolved, not stored: a retired id is no option in the picker, and
            # the browser cannot open a conversation whose model it cannot
            # select. `get_model` is what the next turn will run on anyway - the
            # successor, or the default (research/0058).
            "model_id": get_model(conversation.model_id).id,
            "effort": conversation.effort,
            "code_enabled": conversation.code_enabled,
            # The project it belongs to, for the header and the files panel. The
            # name is the live one, not the snapshot: it labels a link.
            "project": _project_summary(conversation),
            # The answer still being written, if a turn is running - so a
            # conversation opened mid-turn shows it and follows it, instead of
            # ending on the user's question as if nobody were answering. See
            # routes/stream.py's live_turn and research/0044.
            "live": live.get(conversation.id),
            "context_tokens": estimate_tokens(context_chars),
            # Whether the answers' citations are still to be checked, by the route below.
            "checks_citations": legal.checks_answers(groups),
            "messages": [
                {
                    # What Edit names when it replaces a user turn (research/0054).
                    "id": m["id"],
                    "role": m["role"],
                    "content": m["content"],
                    "thinking": m.get("thinking", ""),
                    # Empty on every message stored before segments existed, and
                    # on every user message; the client falls back to `content`.
                    "segments": m.get("segments", []),
                    # Pictures attached to a user turn, by stored name; the
                    # timeline fetches each from the image route below.
                    "images": m.get("images", []),
                    # Set on a follow-up that joined a streaming turn from the
                    # queue, so a browser that lost the stream can tell which of
                    # its queued messages arrived (research/0044).
                    "queue_id": m.get("queue_id", ""),
                    "cost": m.get("cost", 0.0),
                    # What the answer ran on, and whether it was cut short. Both
                    # empty on a message stored before they were kept.
                    "model_id": m.get("model_id", ""),
                    "effort": m.get("effort", ""),
                    "stopped": m.get("stopped", False),
                }
                for m in messages
            ],
        }
    )


def _project_summary(conversation: conversations.Conversation) -> dict | None:
    if not conversation.project_id:
        return None
    project = projects.get_project(current_user.id, conversation.project_id)
    if project is None:
        return None
    return {"id": project.id, "name": project.name}


@chat_bp.route("/api/conversations/<conversation_id>/citations")
@login_required
def conversation_citations(conversation_id: str):
    """Today's citation check of every answer in an NZ law chat, by message id."""
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    groups = tool_groups.enabled(conversation.tool_groups, current_user.username)
    if not legal.checks_answers(groups):
        abort(404)
    messages = conversations.get_messages(conversation_id)
    checks = legal.check_messages(conversation_id, messages)
    return jsonify(
        {"checks": {m["id"]: check for m, check in zip(messages, checks, strict=True) if check}}
    )


@chat_bp.route("/api/conversations/<conversation_id>/law")
@login_required
def legal_source(conversation_id: str):
    """A source read for an owned conversation with the group, served as plain text."""
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None or tool_groups.NZ_LAW not in tool_groups.enabled(
        conversation.tool_groups, current_user.username
    ):
        abort(404)
    citation = request.args.get("citation", "").strip()
    if not citation or len(citation) > 1000:
        abort(400)
    result = legal.service().tool("nz_read", {"citation": citation})
    return Response(
        result.text, mimetype="text/plain", headers={"Cache-Control": "private, no-store"}
    )


# Anything that cannot appear in a header value, plus the two characters that
# would end the quoted filename early. A filename reaches here from model-authored
# code, so a newline in it would otherwise be a header injection.
_UNSAFE_IN_HEADER = re.compile(r'[\x00-\x1f"\\\x7f]')


def _content_disposition(name: str) -> str:
    """
    The header that makes a browser save the file rather than display it.

    Both spellings of the filename, because they are read by different browsers:
    a quoted ASCII form for the old rule, and RFC 5987's `filename*` so a name
    with non-ASCII characters in it survives instead of arriving as question
    marks.
    """
    safe = _UNSAFE_IN_HEADER.sub("_", name) or "download"
    ascii_form = safe.encode("ascii", "replace").decode("ascii")
    return f"attachment; filename=\"{ascii_form}\"; filename*=UTF-8''{quote(safe, safe='')}"


@chat_bp.route("/api/conversations/<conversation_id>/files")
@login_required
def list_workspace_files(conversation_id: str):
    """What is in this conversation's workspace, for the files panel."""
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    return jsonify({"items": workspace_files.list_files(conversation.workspace_id)})


@chat_bp.route("/api/conversations/<conversation_id>/files/<path:path>")
@login_required
def download_workspace_file(conversation_id: str, path: str):
    """
    Download one file from this conversation's workspace.

    This is how a file the model wrote reaches the user: the sandbox pushes the
    workspace to GCS after every command, `share_file` puts a card in the
    timeline, and the card links here. See research/0025.

    Two things are load-bearing.

    **The content type is always `application/octet-stream`, never sniffed.**
    The bytes were written by model-authored code and are served from the origin
    that holds the session cookie, so an HTML or SVG file rendered inline would
    be stored XSS against the user's own account - and would run inside our own
    Content-Security-Policy rather than outside it. Forcing a download and
    forbidding sniffing (`X-Content-Type-Options: nosniff`, set for every
    response in app.py) is what removes that, and it costs nothing: a download is
    what was asked for.

    **A refused path and a missing file are both 404.** Ownership is checked
    first, so a stranger learns nothing either way; a 400 on traversal would tell
    a prober exactly where the boundary is.
    """
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)

    try:
        # The project's workspace for a conversation in one (research/0052): a
        # file shared there is in the folder every conversation in it shares.
        blob = workspace_files.get(conversation.workspace_id, path)
    except ValueError:
        logger.warning("Refused a workspace path outside %s: %r", conversation_id, path)
        abort(404)

    if blob is None:
        abort(404)

    return Response(
        workspace_files.stream(blob),
        mimetype="application/octet-stream",
        headers={
            "Content-Length": str(blob.size),
            "Content-Disposition": _content_disposition(posixpath.basename(path)),
            # The model can overwrite a file it has already shared, so the same
            # URL does not always mean the same bytes - and this is user data on
            # a shared-cache-free path either way.
            "Cache-Control": "private, no-store",
        },
    )


@chat_bp.route("/api/conversations/<conversation_id>/docx-text/<path:path>")
@login_required
def workspace_docx_text(conversation_id: str, path: str):
    """
    A Word document in this conversation's workspace, as markdown-ish text for the
    file viewer (research/0074, R3). JSON, never the file: the viewer shows it
    through the same sanitised markdown path as an answer, and the download route
    above is unchanged. 404 for a refused path as for a missing one (0025).
    """
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    try:
        blob = workspace_files.get(conversation.workspace_id, path)
    except ValueError:
        logger.warning("Refused a workspace path outside %s: %r", conversation_id, path)
        abort(404)
    if blob is None:
        abort(404)
    return docx_text_response(blob, path)


def docx_text_response(blob, path: str):
    """The viewer's JSON for one Word document blob, shared with the project page."""
    if (blob.size or 0) > constants.MAX_DOCX_PREVIEW_BYTES:
        return jsonify({"error": "Too large to preview here. Download it to open it."}), 413
    try:
        text = docx_export.to_text(blob.download_as_bytes())
    except Exception:  # boundary: model- or user-written bytes, any shape
        logger.warning("Could not read %s as a Word document", path, exc_info=True)
        return jsonify({"error": "This is not a Word document that can be previewed."}), 422
    return jsonify({"text": text})


@chat_bp.route("/api/conversations/<conversation_id>/messages/<message_id>/docx")
@login_required
def download_answer_as_word(conversation_id: str, message_id: str):
    """
    One assistant answer as a Word document: the "Word" button (research/0074, R3).

    Built from the message's stored `content`, which is the answer's prose without
    its reasoning or tool rows. Ownership is checked through the conversation, as
    everywhere; anything refused is a 404, as for workspace files (0025). Always
    an attachment.
    """
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    message = conversations.get_message(conversation_id, message_id)
    if message is None or message.get("role") != "assistant" or not message.get("content"):
        abort(404)

    data = docx_export.to_docx(message["content"])
    name = re.sub(r"[\\/:*?<>|]+", " ", conversation.name or "").strip() or "Answer"
    return Response(
        data,
        mimetype=DOCX_MIMETYPE,
        headers={
            "Content-Length": str(len(data)),
            "Content-Disposition": _content_disposition(f"{name[:100]}.docx"),
            "Cache-Control": "private, no-store",
        },
    )


DOCX_MIMETYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@chat_bp.route("/api/conversations/<conversation_id>/images/<name>")
@login_required
def get_image(conversation_id: str, name: str):
    """
    One picture the user attached, served inline for the timeline.

    This is the one place a user-supplied file is served as anything but an
    `application/octet-stream` download, and the reason it is safe is what makes
    the rule above hold everywhere else: the bytes here are not the user's.
    Every object under `images/` was written by `images.prepare` - decoded and
    re-encoded by Pillow as PNG or JPEG - so there is no way to get a byte
    sequence of one's own choosing into this prefix, and an image the browser
    renders inline cannot carry a script. The content type is the one we set on
    the object, and only the two this module writes are ever served; anything
    else under the prefix is treated as absent. See research/0038.

    Refused and missing are both 404, as on the download route.
    """
    if conversations.get_conversation(conversation_id, current_user.id) is None:
        abort(404)

    try:
        blob = images.get(conversation_id, name)
    except ValueError:
        logger.warning("Refused an image name for %s: %r", conversation_id, name)
        abort(404)

    if blob is None or blob.content_type not in images.EXTENSIONS:
        abort(404)

    return Response(
        workspace_files.stream(blob),
        mimetype=blob.content_type,
        headers={
            "Content-Length": str(blob.size),
            # A stored name is a UUID and is never rewritten, so the bytes behind
            # a URL never change - the browser can keep them for the session.
            "Cache-Control": "private, max-age=86400",
        },
    )


@chat_bp.route("/api/conversations/<conversation_id>", methods=["PATCH"])
@login_required
def rename_conversation(conversation_id: str):
    """
    Rename a conversation.

    Only the name is writable here. The previous version accepted an arbitrary
    field dict, which let a user overwrite any field on the document.
    """
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        abort(400, description="Name is required.")

    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    conversations.update_conversation_settings(conversation, name=name)
    return jsonify({"status": "ok", "name": name})


@chat_bp.route("/api/conversations/<conversation_id>/title", methods=["POST"])
@login_required
def name_conversation(conversation_id: str):
    """Refine a new chat's name alongside its answer, inside a separate request."""
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    prompt = conversations.claim_title(conversation)
    if prompt is not None:
        name = None
        if not current_user.is_over_cap:
            try:
                name, model, usage = generate_title(prompt)
            except Exception:
                # Cosmetic network failure: the useful saved fallback remains.
                logger.exception("Title generation failed for %s", conversation_id)
            else:
                # Bill even if a manual rename or delete wins while we generate.
                naming.record_usage(current_user.id, conversation_id, model, usage)
        conversations.finish_title(conversation, name if name != "New Chat" else None)
    # Return the live name, not a generated one that may have lost to a rename.
    refreshed = conversations.get_conversation(conversation_id, current_user.id)
    if refreshed is None:
        abort(404)
    return jsonify({"name": refreshed.name})


@chat_bp.route("/api/conversations/<conversation_id>", methods=["DELETE"])
@login_required
def delete_conversation(conversation_id: str):
    """Delete a conversation and its messages."""
    if not conversations.delete_conversation(conversation_id, current_user.id):
        abort(404)
    return jsonify({"status": "ok"})
