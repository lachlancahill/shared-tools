"""
The admin console.

Authorisation is one hardcoded username (constants.ADMIN_USERNAME) rather than a
role or a flag on the user document - see research/0008 for why. The rule that
matters is that the gate lives on the route, not in the template: hiding the nav
link is cosmetic, `admin_required` is the security boundary.
"""

import logging
from functools import wraps

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.security import generate_password_hash

from chat_kit import config
from chat_kit.data import packages, suggestions, usage
from chat_kit.data.users import User
from chat_kit.llm import AVAILABLE_MODELS, get_model
from chat_kit.llm.models import MODELS_BY_ID
from chat_kit.routes.auth import MIN_PASSWORD_LENGTH, new_account_problems

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

# A cap of 0 means "no cap" (see User.is_over_cap), so it is a valid value. The
# ceiling is here only to catch a typo like a cap entered in cents.
MAX_USAGE_CAP = 10_000.0

# What a new account's cap starts at, the same as the signup page's.
NEW_ACCOUNT_USAGE_CAP = 10.0

# The ranges the usage chart offers, in days. The page opens on the first.
USAGE_RANGES = (30, 7, 90, 365)


def admin_required(view):
    """
    Allow only the admin through, after login_required has run.

    Responds 404 rather than 403 so the console does not advertise its own
    existence to a logged-in non-admin.
    """

    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            logger.warning(
                "Non-admin user %s attempted to reach %s", current_user.username, request.path
            )
            abort(404)
        return view(*args, **kwargs)

    return wrapped


@admin_bp.route("/")
@admin_required
def index():
    """Every account with its spend against its cap."""
    users = User.list_all()
    return render_template(
        "admin.html",
        users=users,
        total_spend=sum(u.estimated_cost for u in users),
        max_usage_cap=MAX_USAGE_CAP,
        models=AVAILABLE_MODELS,
        # Resolved the same way the chat page resolves it, so the console shows
        # the model the user's next chat will actually open with - a retired id
        # falls back to the default rather than showing a name nothing offers.
        default_models={u.id: get_model(u.last_model_id or "").id for u in users},
        # An app signed in through IAP makes each account on first sight and has no
        # passwords, so there is nothing to create here.
        password_sign_in=_password_sign_in(),
        min_password_length=MIN_PASSWORD_LENGTH,
        new_account_usage_cap=NEW_ACCOUNT_USAGE_CAP,
    )


def _password_sign_in() -> bool:
    return config.current().iap_allows is None


def _usage_cap(username: str) -> float | None:
    """The form's cap, or None with the reason flashed.

    Parsing a form field is a real boundary: the browser's number input does not
    stop a hand-written POST carrying "abc".
    """
    try:
        usage_cap = float(request.form.get("usage_cap", ""))
    except ValueError:
        flash(f"Cap for {username} must be a number.")
        return None
    if not 0 <= usage_cap <= MAX_USAGE_CAP:
        flash(f"Cap for {username} must be between 0 and {MAX_USAGE_CAP:.0f}.")
        return None
    return usage_cap


@admin_bp.route("/users", methods=["POST"])
@admin_required
def create_account():
    """Make an account for someone, without handing them the invite code.

    The admin chooses the first password and passes it on; the person can change it
    on their settings page.
    """
    if not _password_sign_in():
        abort(404)
    username = request.form.get("username", "").strip()
    usage_cap = _usage_cap(username or "the new account")
    if usage_cap is None:
        return redirect(url_for("admin.index"))
    password = request.form.get("password", "")
    problems = new_account_problems(username, password)
    if problems:
        flash(" ".join(problems))
        return redirect(url_for("admin.index"))

    user = User.create(username, generate_password_hash(password), usage_cap)
    logger.info("%s created an account for %s", current_user.username, user.username)
    flash(f"Created {user.username} with a cap of ${usage_cap:.2f}. Pass the password on.")
    return redirect(url_for("admin.index"))


@admin_bp.route("/users/<user_id>/cap", methods=["POST"])
@admin_required
def set_usage_cap(user_id: str):
    """Set one user's spend cap."""
    user = User.get_by_id(user_id)
    if user is None:
        abort(404)

    usage_cap = _usage_cap(user.username)
    if usage_cap is None:
        return redirect(url_for("admin.index"))
    user.set_usage_cap(usage_cap)
    flash(f"Cap for {user.username} set to ${usage_cap:.2f}.")
    return redirect(url_for("admin.index"))


@admin_bp.route("/users/<user_id>/model", methods=["POST"])
@admin_required
def set_default_model(user_id: str):
    """Set the model one user's next new chat opens with."""
    user = User.get_by_id(user_id)
    if user is None:
        abort(404)

    model_id = request.form.get("model_id", "")
    # The <select> only offers registered models; a hand-written POST could
    # name anything, and an unknown id would silently become the default at the
    # next page load rather than what was asked for.
    if get_model(model_id).id != model_id:
        flash(f"{model_id!r} is not a model.")
        return redirect(url_for("admin.index"))

    user.set_last_model(model_id)
    flash(f"{user.username} will open new chats with {get_model(model_id).display_name}.")
    return redirect(url_for("admin.index"))


@admin_bp.route("/usage")
@admin_required
def usage_page():
    """Spend over time, stacked by user or by model. The data comes from usage_data."""
    return render_template("usage.html", ranges=USAGE_RANGES)


@admin_bp.route("/api/usage")
@admin_required
def usage_data():
    """
    The usage chart's data: one bucket per period, user and model.

    Names ride along so the browser never has to resolve an id: users from the
    accounts table, models from the registry - a model since retired keeps its
    raw id as its name rather than vanishing from the chart, because the money
    was still spent.
    """
    days = request.args.get("days", type=int)
    if days not in USAGE_RANGES:
        return jsonify({"error": f"days must be one of {USAGE_RANGES}"}), 400

    data = usage.usage_by_period(days)
    users = {u.id: u.username for u in User.list_all()}
    model_ids = {row["model_id"] for row in data["rows"]}
    data["users"] = users
    data["models"] = {
        model_id: MODELS_BY_ID[model_id].display_name if model_id in MODELS_BY_ID else model_id
        for model_id in model_ids
    }
    return jsonify(data)


@admin_bp.route("/packages")
@admin_required
def list_packages():
    """
    What models install in the code environment, most asked for first.

    The list exists to be read from the top and stopped at, exactly as the
    suggestions list is: what is above the line gets baked into the sandbox image
    (research/0024). Ranked by direct asks first, then by total installs, so a
    library everything depends on still sorts high among its equals.
    """
    everything = packages.list_all()
    return render_template(
        "packages.html",
        packages=sorted(
            everything,
            key=lambda p: (p.get("direct_count", 0), p.get("count", 0)),
            reverse=True,
        ),
        total_installs=sum(p.get("count", 0) for p in everything),
    )


@admin_bp.route("/suggestions")
@admin_required
def list_suggestions():
    """
    What the models say they could not do, most recently raised first.

    Ordered by `times_raised` rather than by date, because the whole point of the
    count is that it decides what gets built - the list is meant to be read from
    the top and stopped at.
    """
    everything = suggestions.list_all()
    return render_template(
        "suggestions.html",
        suggestions=sorted(everything, key=lambda s: s["times_raised"], reverse=True),
        statuses=suggestions.STATUSES,
        open_count=sum(1 for s in everything if s["status"] == suggestions.OPEN),
    )


@admin_bp.route("/suggestions", methods=["POST"])
@admin_required
def add_suggestion():
    """
    Record a suggestion by hand.

    The list is meant to be the one place what-to-build-next evidence lives, and
    not all of it comes through the model: a request made in person, or a gap
    the model worked around without logging, belongs on the same list ranked
    against the rest. Entered by the admin, attributed to them, with no
    conversation behind it.
    """
    title = request.form.get("title", "").strip()
    missing = request.form.get("missing", "").strip()
    example_question = request.form.get("example_question", "").strip()
    if not title or not missing:
        flash("A suggestion needs a title and a description of what is missing.")
        return redirect(url_for("admin.list_suggestions"))

    created = suggestions.create(
        title,
        missing,
        example_question,
        username=current_user.username,
        conversation_id="",
    )
    flash(f"Recorded {created['id']}: {created['title']}.")
    return redirect(url_for("admin.list_suggestions"))


@admin_bp.route("/suggestions/<suggestion_id>/status", methods=["POST"])
@admin_required
def set_suggestion_status(suggestion_id: str):
    """
    Mark a suggestion open, planned, done or declined.

    A decline carries a `verdict`, the reason the model reads instead of the
    description from then on (research/0055).
    """
    status = request.form.get("status", "")
    if status not in suggestions.STATUSES:
        flash(f"{status!r} is not a status.")
    elif not suggestions.set_status(suggestion_id, status, request.form.get("verdict", "")):
        flash("That suggestion no longer exists.")
    return redirect(url_for("admin.list_suggestions"))


@admin_bp.route("/suggestions/merge", methods=["POST"])
@admin_required
def merge_suggestions():
    """
    Fold one suggestion into another.

    The backstop for the duplicates the model did not recognise as duplicates -
    which is a judgement it makes with a week-old memory of its own phrasing, so
    it will miss some. See data/suggestions.py.
    """
    source = request.form.get("source_id", "")
    target = request.form.get("target_id", "")
    if suggestions.merge(source, target) is None:
        flash("Could not merge those - check both ids exist and are different.")
    else:
        flash(f"Merged {source} into {target}.")
    return redirect(url_for("admin.list_suggestions"))


@admin_bp.route("/suggestions/<suggestion_id>/delete", methods=["POST"])
@admin_required
def delete_suggestion(suggestion_id: str):
    """Remove one logged in error."""
    if not suggestions.delete(suggestion_id):
        flash("That suggestion no longer exists.")
    return redirect(url_for("admin.list_suggestions"))
