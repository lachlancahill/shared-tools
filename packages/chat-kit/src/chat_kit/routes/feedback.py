"""Signed-in feedback on the same backlog as chat tools and admin triage."""

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from chat_kit import config
from chat_kit.data import suggestions

feedback_bp = Blueprint("kit_feedback", __name__)


@feedback_bp.get("/feedback/")
@login_required
def index():
    items = suggestions.list_all()
    active = [i for i in items if i["status"] in (suggestions.OPEN, suggestions.PLANNED)]
    closed = [i for i in items if i["status"] in (suggestions.DONE, suggestions.DECLINED)]
    return render_template(
        "feedback.html",
        groups=(
            ("Open", sorted(active, key=lambda i: i["times_raised"], reverse=True)),
            ("Closed", closed),
        ),
        max_text=suggestions.FEEDBACK_TEXT_CHARS,
        can_manage=_can_manage(),
        statuses=suggestions.STATUSES,
    )


@feedback_bp.post("/feedback/")
@feedback_bp.post("/api/feedback")
@login_required
def submit():
    body = request.get_json() if request.is_json else request.form
    if not isinstance(body, dict) and request.is_json:
        return jsonify({"error": "Expected a feedback note."}), 400
    text, page, title = (body.get(key, "") for key in ("text", "page", "page_title"))
    if not all(isinstance(value, str) for value in (text, page, title)):
        return jsonify({"error": "Use text for the note and page."}), 400
    try:
        suggestions.submit(text, current_user.username, page=page, page_title=title)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if request.is_json:
        return jsonify({"ok": True})
    return redirect(url_for(".index"), code=303)


def _can_manage() -> bool:
    # A household already shares its chats, and both people manage the shared list.
    return current_user.is_admin or config.current().shared_chats


@feedback_bp.post("/feedback/<item_id>")
@login_required
def manage(item_id: str):
    if not _can_manage():
        abort(403)
    action = request.form.get("action")
    try:
        if action == "edit":
            changed = suggestions.edit_text(item_id, request.form.get("text", ""))
        elif action == "delete":
            changed = suggestions.delete(item_id)
        elif action == "status":
            changed = suggestions.set_status(
                item_id,
                request.form.get("status", ""),
                request.form.get("verdict", ""),
                username=current_user.username,
            )
        else:
            abort(400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not changed:
        abort(404)
    return redirect(url_for(".index"), code=303)
