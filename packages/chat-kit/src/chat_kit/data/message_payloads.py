"""
Lossless overflow storage for messages larger than one Firestore document
(research/0076, D1).
"""

import json

# Leave room for document names, field overhead and future small metadata fields.
INLINE_BYTES = 700_000
CHUNK_BYTES = 500_000
PAYLOAD_FIELDS = frozenset({"content", "thinking", "segments", "read_ids", "images"})


def write_message(batch, reference, message: dict) -> None:
    """Add a message and any overflow parts to the caller's atomic batch.

    Ordinary messages keep their existing shape. Large answers keep all their
    text, tool history and citation provenance in bounded child documents; the
    parent retains metadata needed for ordering and ownership queries.
    """
    payload = {key: value for key, value in message.items() if key in PAYLOAD_FIELDS}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) <= INLINE_BYTES:
        batch.set(reference, message)
        return
    parts = [encoded[start : start + CHUNK_BYTES] for start in range(0, len(encoded), CHUNK_BYTES)]
    # Firestore also bounds a batch to 10 MiB and 500 writes. Refuse an extreme
    # payload clearly before any partial write rather than relying on an RPC error.
    if len(encoded) > 8_000_000:
        raise ValueError("Message exceeds the 8 MB storage budget")
    metadata = {key: value for key, value in message.items() if key not in PAYLOAD_FIELDS}
    metadata["payload_parts"] = len(parts)
    for number, part in enumerate(parts):
        batch.set(reference.collection("payload").document(f"{number:04d}"), {"data": part})
    batch.set(reference, metadata)


def read_message(snapshot) -> dict:
    """Restore one message, refusing incomplete parts rather than losing text silently."""
    message = dict(snapshot.to_dict())
    count = message.pop("payload_parts", 0)
    if count:
        parts = list(snapshot.reference.collection("payload").order_by("__name__").stream())
        if [part.id for part in parts] != [f"{number:04d}" for number in range(count)]:
            raise ValueError(f"Incomplete stored message {snapshot.id}")
        message.update(json.loads(b"".join(part.to_dict()["data"] for part in parts)))
    return message
