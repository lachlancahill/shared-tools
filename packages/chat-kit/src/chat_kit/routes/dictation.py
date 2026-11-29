"""The microphone's one endpoint: a recording in, its words out (shared-tools 0016 D2)."""

import logging

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from chat_kit import transcription

logger = logging.getLogger(__name__)

dictation_bp = Blueprint("dictation", __name__)


@dictation_bp.route("/api/transcribe", methods=["POST"])
@login_required
def transcribe() -> tuple:
    """
    Transcribe everything recorded so far.

    Called every second or so while the microphone is open, each time with the whole
    recording, and each answer replaces the last (`transcription.py`). The cost is
    logged, not put on the usage ledger: a recording is a hundredth of a cent spread over
    a request a second, and a ledger row each would outnumber every turn's.
    """
    upload = request.files.get("audio")
    if upload is None:
        return jsonify({"error": "No recording was sent."}), 400
    audio = upload.read()
    if len(audio) > transcription.MAX_AUDIO_BYTES:
        return jsonify({"error": "That recording is too large to transcribe."}), 413
    result = transcription.transcribe(audio, upload.mimetype)
    logger.info(
        "Transcribed %.1fs of audio for %s ($%.5f)", result.seconds, current_user.id, result.cost
    )
    return jsonify({"text": result.text}), 200
