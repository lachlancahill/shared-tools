"""
Login, logout, signup, and password change.
"""

import hmac
import logging

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from chat_kit.data import throttle
from chat_kit.data.users import User

logger = logging.getLogger(__name__)

auth_bp = Blueprint("auth", __name__)

MIN_PASSWORD_LENGTH = 10

# Failed logins allowed per username per window. Keyed by the name typed, not by
# the account, so a name that does not exist is throttled exactly like one that
# does and the lockout says nothing about which is which. Anyone can lock a
# known username out for a quarter of an hour this way; with remember-me
# sessions lasting a year that is rarely felt, and it is the standard price.
LOGIN_FAILURE_LIMIT = 5
LOGIN_WINDOW_SECONDS = 15 * 60

# Failed signups allowed per window, across everyone. Global rather than per
# client because the invite code is one secret shared by every signup, and the
# client address behind Cloud Run's front end is not something to build a lock
# on. Accounts are created a handful of times a year, so an attacker holding
# signup shut for an hour costs nothing. See research/0045.
SIGNUP_FAILURE_LIMIT = 5
SIGNUP_WINDOW_SECONDS = 60 * 60
SIGNUP_THROTTLE_KEY = "signup"

TOO_MANY_ATTEMPTS = "Too many failed attempts. Try again later."


def new_account_problems(username: str, password: str) -> list[str]:
    """What stops an account being made with this name and password, if anything.

    Shared by signup and the admin console, so an account made either way meets the
    same rules.
    """
    problems = []
    if not username:
        problems.append("Username is required.")
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if not problems and User.get_by_username(username):
        problems.append("That username is taken.")
    return problems


def _safe_next_url(candidate: str | None) -> str:
    """
    Only follow a `next` parameter that points back at this site.

    An unchecked `next` is an open redirect - an attacker can send a login link
    that bounces the user to their own page after a real login. Browsers read a
    backslash after the first slash as a second slash, another site, so it is refused too.
    """
    if candidate and candidate.startswith("/") and not candidate.startswith(("//", "/\\")):
        return candidate
    return url_for("chat.index")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("chat.index"))

    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        throttle_key = f"login:{username.strip().lower()}"

        # Checked before the password, or a locked-out guesser would still
        # learn when they hit the right one.
        if throttle.is_locked(throttle_key, LOGIN_FAILURE_LIMIT, LOGIN_WINDOW_SECONDS):
            logger.warning("Login throttled for username %r", username)
            flash(TOO_MANY_ATTEMPTS)
            return render_template("login.html"), 429

        user = User.get_by_username(username)

        if user and check_password_hash(user.password_hash, password):
            login_user(user, remember=True)
            logger.info("User %s logged in", user.username)
            # Previously redirected to url_for('static_version.inject_version'),
            # which names a context processor rather than a route and raised
            # BuildError - so any login without a ?next= returned a 500.
            return redirect(_safe_next_url(request.args.get("next")))

        logger.info("Failed login attempt for username %r", username)
        throttle.record_failure(throttle_key, LOGIN_WINDOW_SECONDS)
        flash("Invalid username or password.")

    return render_template("login.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@auth_bp.route("/change_password", methods=["POST"])
@login_required
def change_password():
    """The settings page's password form; what happened is said back on it."""
    old_password = request.form.get("old_password", "")
    new_password = request.form.get("new_password_1", "")
    confirmation = request.form.get("new_password_2", "")

    errors = []
    if not check_password_hash(current_user.password_hash, old_password):
        errors.append("Current password is incorrect.")
    if new_password != confirmation:
        errors.append("New passwords do not match.")
    if len(new_password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

    if errors:
        flash(" ".join(errors))
    else:
        current_user.set_password_hash(generate_password_hash(new_password))
        logger.info("User %s changed their password", current_user.username)
        flash("Password updated.")
    return redirect(url_for("prompts.index"))


@auth_bp.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        secret = request.form.get("secret_key", "")
        usage_cap = float(request.form.get("usage_cap") or 0)

        if throttle.is_locked(SIGNUP_THROTTLE_KEY, SIGNUP_FAILURE_LIMIT, SIGNUP_WINDOW_SECONDS):
            logger.warning("Signup throttled")
            flash(TOO_MANY_ATTEMPTS)
            return render_template("signup.html"), 429

        errors = []
        # Constant-time, so the comparison's duration says nothing about how
        # much of a guess was right.
        expected = current_app.config["ACCOUNT_CREATION_SECRET"]
        if not hmac.compare_digest(secret.encode(), expected.encode()):
            throttle.record_failure(SIGNUP_THROTTLE_KEY, SIGNUP_WINDOW_SECONDS)
            errors.append("Invalid secret key.")
        else:
            errors += new_account_problems(username, password)

        if errors:
            flash(" ".join(errors))
        else:
            User.create(username, generate_password_hash(password), usage_cap)
            logger.info("Created account for %s", username)
            flash("Account created. You can now log in.")
            return redirect(url_for("auth.login"))

    return render_template("signup.html")
