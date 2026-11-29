"""
Routing reasoning to the thinking channel.

Two wire shapes exist over the OpenAI-compatible protocol. Current DeepSeek
models (DeepSeek-V4-Flash, DeepSeek-V3.2/4 line) stream their chain of thought
on a non-standard `reasoning_content` delta field while `content` stays empty -
verified live on 2026-08-07, and this is why llm-catalogue's probe_model.py reads it off the raw
payload. Older reasoning models inline their reasoning in the same `content`
field as the answer, wrapped in ` thinking... response` tags. Both must land in
the collapsible thinking channel; without them the reasoning either vanishes
entirely or renders as literal markup in the reply.
"""

from types import SimpleNamespace
from unittest.mock import patch

from chat_kit.llm.base import TextDelta, ThinkingDelta
from chat_kit.llm.models import Provider
from chat_kit.llm.openai_client import _ThinkTagSplitter, stream_completion


def collect(chunks: list[str]) -> tuple[str, str]:
    """Feed chunks through a splitter and return (answer, reasoning)."""
    splitter = _ThinkTagSplitter()
    answer, thinking = [], []
    events = []
    for chunk in chunks:
        events.extend(splitter.feed(chunk))
    events.extend(splitter.flush())
    for event in events:
        if isinstance(event, ThinkingDelta):
            thinking.append(event.text)
        elif isinstance(event, TextDelta):
            answer.append(event.text)
    return "".join(answer), "".join(thinking)


def test_plain_text_passes_through_untouched():
    answer, thinking = collect(["Hello ", "world"])
    assert answer == "Hello world"
    assert thinking == ""


def test_thinking_block_is_separated_from_the_answer():
    answer, thinking = collect(["<think>reasoning here</think>The answer"])
    assert answer == "The answer"
    assert thinking == "reasoning here"


def test_tag_split_across_chunk_boundaries():
    """
    The failure mode this class exists for: a tag arriving in pieces.

    A naive implementation emits '<thi' as visible text and then never
    recognises the tag.
    """
    answer, thinking = collect(["<thi", "nk>hidden</thi", "nk>visible"])
    assert answer == "visible"
    assert thinking == "hidden"


def test_single_character_chunks():
    """Worst case: every character arrives separately."""
    answer, thinking = collect(list("<think>abc</think>xyz"))
    assert answer == "xyz"
    assert thinking == "abc"


def test_unclosed_thinking_block_is_not_lost():
    """A truncated stream should still surface what it produced."""
    answer, thinking = collect(["<think>started but never"])
    assert answer == ""
    assert thinking == "started but never"


def test_text_before_a_thinking_block_is_preserved():
    answer, thinking = collect(["intro ", "<think>mid</think>", " outro"])
    assert answer == "intro  outro"
    assert thinking == "mid"


def test_angle_brackets_that_are_not_tags_survive():
    answer, thinking = collect(["if a < b and c > d then"])
    assert answer == "if a < b and c > d then"
    assert thinking == ""


def test_reasoning_content_deltas_stream_to_the_thinking_channel():
    """
    DeepSeek models send the chain of thought on `reasoning_content` while
    `content` is empty. If the client only reads `content`, that reasoning is
    dropped - it streams, costs tokens, and never reaches the collapsible block.
    """
    model = SimpleNamespace(
        provider=Provider.DEEPINFRA,
        api_model_name="deepseek-ai/DeepSeek-V4.1-Flash",
        supports_temperature=True,
        max_output_tokens=1024,
    )

    def delta(content=None, reasoning=None):
        fields = {"content": content, "tool_calls": None}
        if reasoning is not None:
            fields["reasoning_content"] = reasoning
        return SimpleNamespace(**fields)

    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=40,
        prompt_tokens_details=None,
        estimated_cost=0.001,
    )
    chunks = [
        SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=delta(reasoning="Let me"))]),
        SimpleNamespace(
            usage=None, choices=[SimpleNamespace(delta=delta(reasoning=" work it out"))]
        ),
        SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=delta(content="Answer."))]),
        SimpleNamespace(usage=usage, choices=[]),
    ]
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: iter(chunks)),
        )
    )

    with patch("chat_kit.llm.openai_client._client", return_value=client):
        events = list(stream_completion(model, "sys", [], 0.0, "high"))

    answer = "".join(e.text for e in events if isinstance(e, TextDelta))
    thinking = "".join(e.text for e in events if isinstance(e, ThinkingDelta))
    assert answer == "Answer."
    assert thinking == "Let me work it out"
