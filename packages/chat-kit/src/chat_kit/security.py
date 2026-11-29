"""
CSRF protection.

Small enough to own outright rather than take a dependency: a random token is
minted per session, rendered into pages, and required on every state-changing
request. SameSite=Lax cookies already block most cross-site form posts; this
closes the rest, including the fetch()-driven endpoints.

**A page outlives its session.** The token lives in the session cookie, and signing
in is remembered by another one (Flask-Login's, for a year). While the session
cookie ended with the browser, a phone that dropped it left an open page signed in
and holding a token nothing matched: Send was refused, and so was Log out. The
session now lasts as long as the sign-in, and a refusal says `csrf` so the page can
ask `/api/csrf` for the current token and send again (research/0076, D2).
"""

import hmac
import logging
import secrets

from flask import Response, jsonify, redirect, request, session, url_for

logger = logging.getLogger(__name__)

CSRF_SESSION_KEY = "_csrf_token"
CSRF_HEADER = "X-CSRF-Token"
CSRF_FORM_FIELD = "csrf_token"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_csrf_token() -> str:
    """Return this session's CSRF token, creating it on first use."""
    if not session.permanent:
        session.permanent = True
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def verify_csrf() -> Response | tuple[Response, int] | None:
    """
    Refuse a state-changing request that does not carry the right token.

    Registered as a before_request hook, so a new endpoint is protected by
    default rather than by remembering to opt in.
    """
    if request.method in SAFE_METHODS:
        return None

    expected = session.get(CSRF_SESSION_KEY)
    supplied = request.headers.get(CSRF_HEADER) or request.form.get(CSRF_FORM_FIELD)

    # compare_digest avoids leaking token bytes through timing.
    if expected and supplied and hmac.compare_digest(expected, supplied):
        return None

    logger.warning("CSRF check failed for %s %s", request.method, request.path)
    # An out-of-date sign-in or log-out form: a fresh page to do it from. The login
    # page sends anyone already signed in on to the chat.
    if request.blueprint == "auth":
        return redirect(url_for("auth.login"))
    return jsonify(
        {"error": "This page was out of date. Reload it and try again.", "csrf": True}
    ), 400
