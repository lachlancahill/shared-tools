"""
Keep a live snapshot inside one Firestore document (research/0076, D1).

Only the preview is shortened: the turn's own segments are never touched, and the
message it stores at the end is whole (data/message_payloads.py).
"""

import json

# Well under Firestore's 1 MiB, which also counts field names and the record's own fields.
LIVE_SEGMENT_BYTES = 700_000
LIVE_TEXT_CHARS = 100_000
OMITTED = "[Left out of the live view of this long turn. It is saved in full.]"


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def bounded_segments(segments: list[dict]) -> list[dict]:
    """
    The segments, with the oldest reasoning and tool details left out until they fit.

    Every segment keeps its place, because the browser redraws from the first one
    that changed and finds opened steps by position.
    """
    size = _size(segments)
    if size <= LIVE_SEGMENT_BYTES:
        return segments
    shortened = list(segments)
    for index, segment in enumerate(segments):
        if segment["type"] == "thinking":
            replacement = {**segment, "text": OMITTED}
        elif segment["type"] == "tool":
            replacement = {**segment, "arguments": {}, "preview": OMITTED}
        else:
            continue
        size += _size(replacement) - _size(segment)
        shortened[index] = replacement
        if size <= LIVE_SEGMENT_BYTES:
            return shortened
    # The answer's own text, or a citation panel, is over the limit by itself.
    text = "".join(segment["text"] for segment in segments if segment["type"] == "text")
    return [{"type": "text", "text": f"{OMITTED}\n\n{text[-LIVE_TEXT_CHARS:]}"}]
