"""The one endpoint that starts a direct browser-to-GCS upload."""

import logging

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from chat_kit import constants, uploads

logger = logging.getLogger(__name__)

uploads_bp = Blueprint("uploads", __name__)


@uploads_bp.route("/api/uploads", methods=["POST"])
@login_required
def create() -> tuple:
    """
    Mint a resumable upload session for one file.

    The session URL is the only thing the browser needs; it carries no session
    cookie and is bound to this page's origin. The object name is built from the
    authenticated user id and a fresh UUID, never from the request.
    """
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name") or "").strip()
    size = payload.get("size")
    if not name or isinstance(size, bool) or not isinstance(size, int) or size < 1:
        return jsonify({"error": "A file name and a positive size are required."}), 400
    if size > constants.MAX_ATTACHMENT_BYTES:
        return (
            jsonify(
                {
                    "error": f"{name} is over the "
                    f"{constants.MAX_ATTACHMENT_BYTES // 1_000_000} MB limit."
                }
            ),
            400,
        )

    origin = request.headers.get("Origin")
    if origin:
        scheme = "https" if constants.IS_HTTPS_DEPLOYMENT else request.scheme
        if origin != f"{scheme}://{request.host}":
            logger.warning("Refused an upload session from origin %r", origin)
            return jsonify({"error": "Bad origin."}), 400

    try:
        return jsonify(uploads.create_session(current_user.id, name, size, origin))
    except uploads.UploadError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        # A storage outage is a real boundary: the browser cannot upload
        # anywhere else, so say so rather than presenting a broken upload.
        logger.exception("Could not create an upload session for %s", name)
        return jsonify({"error": "Uploads are unavailable just now."}), 503
