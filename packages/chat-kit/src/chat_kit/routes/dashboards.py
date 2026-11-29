"""
Dashboards, served as pages: one route per kind of owner, one way of serving.

A conversation's link is what the card in its timeline loads; a project's is what
the project page lists, so a dashboard can be reopened without finding the chat
that made it. A conversation in a project resolves to the project's workspace
(research/0052), so both links reach the same file.

Everything about what makes this safe is in `dashboards.content_security_policy`,
and the one thing this module must do is send it on every response. Refused and
missing are both 404, like every other workspace route (research/0025).
"""

import logging

from flask import Blueprint, Response, abort, request, url_for
from flask_login import current_user, login_required

from chat_kit import constants, dashboards
from chat_kit.data import conversations, projects

logger = logging.getLogger(__name__)

dashboards_bp = Blueprint("dashboards", __name__)


def _serve(workspace_id: str, name: str) -> Response:
    try:
        dashboard = dashboards.load(workspace_id, name)
    except ValueError:
        logger.warning("Refused a dashboard name in %s: %r", workspace_id, name)
        abort(404)
    if dashboard is None:
        abort(404)

    # Cloud Run terminates TLS, so the request Flask sees is plain HTTP; the
    # origin the browser loaded the page from is the deployment's.
    scheme = "https" if constants.IS_HTTPS_DEPLOYMENT else "http"
    return Response(
        dashboards.render(dashboard, lambda filename: url_for("static", filename=filename)),
        mimetype="text/html",
        headers={
            "Content-Security-Policy": dashboards.content_security_policy(
                f"{scheme}://{request.host}"
            ),
            # The model rewrites a dashboard in place, so the same URL does not
            # mean the same page from one turn to the next.
            "Cache-Control": "private, no-store",
        },
    )


@dashboards_bp.route("/dashboards/c/<conversation_id>/<name>")
@login_required
def conversation_dashboard(conversation_id: str, name: str):
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    return _serve(conversation.workspace_id, name)


@dashboards_bp.route("/dashboards/p/<project_id>/<name>")
@login_required
def project_dashboard(project_id: str, name: str):
    project = projects.get_project(current_user.id, project_id)
    if project is None:
        abort(404)
    return _serve(project.workspace_id, name)
