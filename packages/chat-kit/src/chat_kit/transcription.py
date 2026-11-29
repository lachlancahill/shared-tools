"""
Speech to text, so a question can be spoken instead of typed (shared-tools 0016 D2).

The composer's microphone sends everything recorded *so far* every second, and this
turns each clip into the whole sentence up to that point (`static/js/voice.js`). The
provider is DeepInfra, running NVIDIA's Nemotron ASR: the clinic app measured it in its
research 0072 and 0148 and the kit took it from there.

- **There is no streaming route.** The model is a streaming architecture served as one
  POST returning one transcript, so the live effect is the page re-transcribing a
  growing clip, and the text never has to be stitched together.
- **The browser's own recording goes straight through.** WebM/Opus (Chrome, Firefox)
  and MP4 (Safari) are both accepted, so nothing re-encodes and there is no ffmpeg.

DeepInfra's own inference route rather than its OpenAI-compatible one, because it
reports the clip's `cost` and `duration`, and a figure the app charges is the figure
the provider reported.
"""

import logging
from dataclasses import dataclass

import httpx

from chat_kit.constants import PROVIDER_API_KEYS

logger = logging.getLogger(__name__)

MODEL = "nvidia/Nemotron-3.5-ASR-Streaming-Multilingual-0.6b"
ENDPOINT = f"https://api.deepinfra.com/v1/inference/{MODEL}"

# The provider says naming the language improves accuracy and latency, and every app on
# the kit is used in English. A wrongly detected language is a sentence of nonsense.
LANGUAGE = "en"

# One clip's round trip is about 1.4 s whatever its length, so twenty is a stall.
TIMEOUT_SECONDS = 20

# Opus at the browser's default bitrate is about 4 KB a second, so this is half an hour
# of talking, far past the page's own two-minute limit. It refuses a body that is not a
# recording from the page before it is paid for.
MAX_AUDIO_BYTES = 8 * 1024 * 1024

# What to call the upload, by what the browser recorded. The extension tells the service
# where to start decoding, so it follows the declared type, not a name the browser chose.
EXTENSIONS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


@dataclass(frozen=True)
class Transcript:
    """One clip, transcribed, with the provider's own seconds and cost for it."""

    text: str
    seconds: float
    cost: float


def available() -> bool:
    """Whether the microphone is offered: it needs the DeepInfra key."""
    return bool(PROVIDER_API_KEYS.get("deepinfra"))


def filename_for(content_type: str) -> str:
    """The name to upload a recording under, from its media type without parameters."""
    media_type = (content_type or "").split(";")[0].strip().lower()
    return f"speech.{EXTENSIONS.get(media_type, 'webm')}"


def transcribe(audio: bytes, content_type: str) -> Transcript:
    """The words in one recording. Silence comes back as "", not an invented sentence."""
    response = httpx.post(
        ENDPOINT,
        headers={"Authorization": f"Bearer {PROVIDER_API_KEYS['deepinfra']}"},
        files={
            "audio": (
                filename_for(content_type),
                audio,
                content_type or "application/octet-stream",
            )
        },
        data={"language": LANGUAGE},
        timeout=TIMEOUT_SECONDS,
    )
    # The provider says why in the body, which is the only useful part of the error.
    if response.is_error:
        raise RuntimeError(
            f"DeepInfra could not transcribe the recording ({response.status_code}): "
            f"{response.text[:300]}"
        )
    payload = response.json()
    return Transcript(
        text=(payload.get("text") or "").strip(),
        seconds=payload.get("duration") or 0.0,
        cost=(payload.get("inference_status") or {}).get("cost") or 0.0,
    )
