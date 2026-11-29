"""A long paid answer must survive Firestore's per-document size boundary."""

import copy
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.cloud.firestore_v1 import _helpers
from google.cloud.firestore_v1.types import Document

from chat_kit.data.live_segments import LIVE_SEGMENT_BYTES, bounded_segments
from chat_kit.data.message_payloads import read_message, write_message


@pytest.mark.parametrize("length", [10, 350_000])
def test_message_payload_round_trips_full_unicode_answer_and_provenance(length):
    reference = MagicMock()
    reference.id = "answer"
    reference.collection.return_value.document.side_effect = lambda name: SimpleNamespace(id=name)
    message = {
        "id": "answer",
        "role": "assistant",
        "created_at": datetime.now(UTC),
        "content": "法🙂" * length,
        "segments": [{"type": "text", "text": "法🙂" * length}],
        "thinking": "Reasoning",
        "read_ids": ["case#104"],
        "images": [],
    }
    batch = MagicMock()
    write_message(batch, reference, message)
    writes = batch.set.call_args_list
    # Measure actual protobuf bytes, not Python characters or an ASCII estimate.
    assert all(
        Document(fields=_helpers.encode_dict(call.args[1]))._pb.ByteSize() < 800_000
        for call in writes
    )
    root = next(call.args[1] for call in writes if call.args[0] is reference)
    parts = [
        SimpleNamespace(id=call.args[0].id, to_dict=lambda data=call.args[1]: data)
        for call in writes
        if call.args[0] is not reference
    ]
    reference.collection.return_value.order_by.return_value.stream.return_value = parts
    restored = read_message(
        SimpleNamespace(id="answer", reference=reference, to_dict=lambda: dict(root))
    )
    assert restored == message
    if parts:
        reference.collection.return_value.order_by.return_value.stream.return_value = parts[:-1]
        with pytest.raises(ValueError, match="Incomplete"):
            read_message(
                SimpleNamespace(id="answer", reference=reference, to_dict=lambda: dict(root))
            )


def test_live_preview_is_bounded_without_mutating_the_final_answer():
    segments = [
        {"type": "thinking", "text": "reasoning " * 100_000},
        *[
            {
                "type": "tool",
                "name": "nz_read",
                "arguments": {"citation": str(n)},
                "preview": "法" * 2000,
            }
            for n in range(240)
        ],
        {"type": "text", "text": "The full final answer."},
    ]
    original = copy.deepcopy(segments)
    shortened = bounded_segments(segments)
    assert len(json.dumps(shortened, ensure_ascii=False).encode()) < LIVE_SEGMENT_BYTES + 10_000
    assert [s["type"] for s in shortened] == [s["type"] for s in segments]
    assert shortened[-1] == segments[-1]
    assert segments == original
    huge = [{"type": "text", "text": "🙂" * 350_000}]
    assert len(json.dumps(bounded_segments(huge), ensure_ascii=False).encode()) < LIVE_SEGMENT_BYTES
