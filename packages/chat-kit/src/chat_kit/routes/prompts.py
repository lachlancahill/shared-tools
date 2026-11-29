"""
The settings page, and the API behind its prompt library and "About you".

Two surfaces on purpose, because writing a prompt and choosing one are different
jobs. The composer's Prompt dialog picks from the library; the settings page is
where a prompt is actually written, with the room to write it in.

Applying a prompt to a conversation is not here - that goes through the chat
stream like every other setting, because a conversation stores the resolved text
rather than a reference (see data/prompts.py).
"""

import logging

from flask import Blueprint, abort, jsonify, render_template, request
from flask_login import current_user, login_required

from chat_kit import config, constants
from chat_kit.data import prompts
from chat_kit.data.prompts import PromptLimitReached

logger = logging.getLogger(__name__)

prompts_bp = Blueprint("prompts", __name__)


@prompts_bp.route("/settings")
@login_required
def index():
    """Settings: "About you", the prompt library, the theme and the password."""
    return render_template(
        "settings.html",
        default_prompt=config.current().default_system_prompt,
        profile=current_user.profile,
        max_profile=constants.MAX_PROFILE_CHARS,
    )


@prompts_bp.route("/api/profile")
@login_required
def get_profile():
    """The user's "About you", which every one of their conversations is sent."""
    return jsonify({"profile": current_user.profile})


@prompts_bp.route("/api/profile", methods=["PUT"])
@login_required
def put_profile():
    """Replace "About you". Applies from each conversation's next turn."""
    profile = (request.get_json(silent=True) or {}).get("profile")
    if not isinstance(profile, str):
        abort(400, description="A profile is text.")
    if len(profile.strip()) > constants.MAX_PROFILE_CHARS:
        abort(400, description=f"Keep it under {constants.MAX_PROFILE_CHARS:,} characters.")
    current_user.set_profile(profile)
    return jsonify({"profile": current_user.profile})


@prompts_bp.route("/api/prompts")
@login_required
def list_prompts():
    """Every saved prompt, for the picker in the chat settings panel."""
    return jsonify({"items": [p.as_json() for p in prompts.list_prompts(current_user.id)]})


@prompts_bp.route("/api/prompts", methods=["POST"])
@login_required
def create_prompt():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        abort(400, description="A name is required.")

    try:
        saved = prompts.create_prompt(current_user.id, name, payload.get("text") or "")
    except PromptLimitReached as exc:
        abort(400, description=str(exc))
    return jsonify(saved.as_json())


@prompts_bp.route("/api/prompts/<prompt_id>", methods=["PATCH"])
@login_required
def update_prompt(prompt_id: str):
    payload = request.get_json(silent=True) or {}
    name = payload.get("name")
    saved = prompts.update_prompt(
        current_user.id,
        prompt_id,
        name=name.strip() if isinstance(name, str) else None,
        text=payload.get("text") if isinstance(payload.get("text"), str) else None,
    )
    if saved is None:
        abort(404)
    return jsonify(saved.as_json())


@prompts_bp.route("/api/prompts/<prompt_id>", methods=["DELETE"])
@login_required
def delete_prompt(prompt_id: str):
    if not prompts.delete_prompt(current_user.id, prompt_id):
        abort(404)
    return jsonify({"status": "ok"})
