"""
Image generation and editing: the `images` skill and the two tools it carries.

What is pinned here is the shape of the call to the provider, the shape of what
comes back into the app - a re-encoded picture under the images prefix, a card
for the timeline, a charge for the bill - and the sentences the model gets when
something it asked for cannot be done. The provider itself is mocked; the live
measurements that fixed the constants are in research/0043.
"""

import base64
import io
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from chat_kit import constants, images, skills
from chat_kit.data import conversations
from chat_kit.llm.base import ChatMessage, ImageContent, ToolCall, ToolResult, Usage
from chat_kit.tools import TOOLS_BY_NAME, ToolContext, run_tool, skill_body
from chat_kit.tools.image_generation import _cost, _snap, generate_image, list_images
from chat_kit.tools.skill import check_arguments
from chat_kit.turn import _persist


def _context(loaded=("images",)) -> ToolContext:
    return ToolContext(user_id="u1", username="lachlan", conversation_id="c1", skills=list(loaded))


def _jpeg(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (200, 40, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


# The usage a 1024x1024 medium picture reported on 2026-09-23.
USAGE = {
    "input_tokens": 26,
    "input_tokens_details": {"image_tokens": 0, "text_tokens": 26},
    "output_tokens": 439,
    "total_tokens": 465,
}
USAGE_COST = (26 * 5.00 + 439 * 30.00) / 1_000_000


def _provider_reply(raw: bytes, status_code: int = 200) -> SimpleNamespace:
    """What OpenAI's Images API answers, as measured on 2026-09-23."""
    encoded = base64.b64encode(raw).decode("ascii")
    return SimpleNamespace(
        status_code=status_code,
        text="" if status_code == 200 else '{"error": {"message": "server error"}}',
        json=lambda: {
            "created": 1790000000,
            "data": [{"b64_json": encoded}],
            "output_format": "jpeg",
            "quality": "medium",
            "size": "1216x832",
            "usage": USAGE,
        },
    )


class FakeBlob:
    def __init__(self, data: bytes, content_type: str = images.JPEG):
        self.data = data
        self.content_type = content_type

    def download_as_bytes(self) -> bytes:
        return self.data


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "openai", "test-key")
    monkeypatch.setattr(constants, "IMAGES_BUCKET", "test-bucket")


@pytest.fixture
def kept(monkeypatch):
    """Capture what the tool stores, without touching GCS."""
    stored: list[images.PreparedImage] = []

    def fake_store(conversation_id: str, image: images.PreparedImage) -> str:
        stored.append(image)
        return f"{'a' * 32}.jpg"

    monkeypatch.setattr("chat_kit.tools.image_generation.image_store.store", fake_store)
    return stored


# --- The skill ---


def test_the_images_skill_carries_both_tools_and_the_index_says_when_to_load_it():
    skill = skills.SKILLS_BY_NAME["images"]
    assert skill.tools == ("generate_image", "list_images")
    assert all(TOOLS_BY_NAME[name].skill == "images" for name in skill.tools)
    assert "picture" in skills.index()


def test_the_body_documents_the_reference_argument_and_the_handle():
    """
    The model reads the argument shape only here, and the `stored as` handle is
    the whole link between an upload and an edit of it.
    """
    body = skill_body("images")
    assert '"images"' in body
    assert "stored as" in body
    # Both outcomes are documented: the tool result says which one applies.
    assert "if the picture is attached" in body
    assert "you are not shown it" in body


def test_the_attachments_skill_points_at_the_handle():
    assert "stored as" in skills.SKILLS_BY_NAME[skills.ATTACHMENTS].prose


# --- The validator, extended for the reference list ---


def test_the_validator_checks_the_items():
    schema = TOOLS_BY_NAME["generate_image"].parameters
    assert check_arguments("g", schema, {"prompt": "x", "images": ["a.jpg", "b.png"]}) == ""
    assert "should be a array" in check_arguments("g", schema, {"prompt": "x", "images": "a.jpg"})
    assert "should be a string" in check_arguments("g", schema, {"prompt": "x", "images": [1]})


# --- Sizes and cost ---


@pytest.mark.parametrize(
    ("asked", "sent"),
    [
        (1024, 1024),
        (1000, 992),  # off the 16-pixel grid is a 400; rounded down instead
        (1216, 1216),
    ],
)
def test_a_size_is_snapped_to_the_grid_the_endpoint_accepts(asked, sent):
    assert _snap(asked) == sent


def test_the_cost_is_the_reported_usage_at_the_listed_prices():
    """Text in, reference images in and the picture out are each priced apart."""
    assert _cost(USAGE) == pytest.approx(USAGE_COST)
    edit = {
        "input_tokens": 1021,
        "input_tokens_details": {"image_tokens": 988, "text_tokens": 33},
        "output_tokens": 158,
    }
    assert _cost(edit) == pytest.approx((33 * 5 + 988 * 8 + 158 * 30) / 1_000_000)


# --- generate_image ---


def test_a_generation_posts_the_prompt_bills_the_call_and_queues_the_picture(key, kept):
    ctx = _context()
    raw = _jpeg(1216, 832)

    with patch(
        "chat_kit.tools.image_generation.httpx.post", return_value=_provider_reply(raw)
    ) as post:
        result = generate_image("a red boat", ctx, width=1216, height=832)

    assert post.call_args.args[0] == constants.IMAGE_GENERATION_URL
    assert post.call_args.kwargs["json"] == {
        "model": constants.IMAGE_MODEL,
        "prompt": "a red boat",
        "quality": constants.IMAGE_QUALITY,
        "output_format": "jpeg",
        "size": "1216x832",
    }
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"

    # Re-encoded by Pillow and kept at the size it was made, not the upload ceiling.
    assert len(kept) == 1
    assert (kept[0].width, kept[0].height) == (1216, 832)
    assert kept[0].media_type == images.JPEG

    # Priced from the reported usage, on the context for the route to bill.
    assert ctx.charges == [pytest.approx(USAGE_COST)]

    # A card for the timeline, with the prompt as its caption.
    assert ctx.shared == [
        {
            "type": "image",
            "name": f"{'a' * 32}.jpg",
            "width": 1216,
            "height": 832,
            "bytes": len(kept[0].data),
            "prompt": "a red boat",
            "cost": pytest.approx(USAGE_COST),
        }
    ]

    # The model is told the name to edit by and that it is not looking at it.
    assert f"stored as `{'a' * 32}.jpg`" in result
    assert "you are not shown it" in result


def test_without_a_size_the_endpoint_chooses(key, kept):
    """
    `auto` picks a shape for the prompt, and for an edit keeps the reference's
    proportions - so no size is sent rather than a guessed square.
    """
    with patch(
        "chat_kit.tools.image_generation.httpx.post", return_value=_provider_reply(_jpeg(64, 64))
    ) as post:
        generate_image("a red boat", _context())

    assert "size" not in post.call_args.kwargs["json"]


def test_half_a_size_is_refused_before_any_money_is_spent(key):
    with patch("chat_kit.tools.image_generation.httpx.post") as post:
        result = generate_image("x", _context(), width=1536)
    post.assert_not_called()
    assert "both width and height" in result


def test_a_generation_is_kept_at_the_size_it_was_made(key, kept):
    """
    An upload is fitted inside MAX_IMAGE_EDGE because a model is going to be
    sent it. A generated picture is for the user, and is kept as made.
    """
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(_jpeg(3840, 2160)),
    ):
        generate_image("big", _context(), width=3840, height=2160)

    assert (kept[0].width, kept[0].height) == (3840, 2160)


def test_an_edit_goes_to_the_edit_endpoint_with_the_references_as_data_urls(key, kept):
    first = FakeBlob(_jpeg(1216, 832))
    second = FakeBlob(b"\x89PNG-not-really", images.PNG)
    lookup = {"1" * 32 + ".jpg": first, "2" * 32 + ".png": second}

    with (
        patch(
            "chat_kit.tools.image_generation.image_store.get",
            side_effect=lambda _c, name: lookup[name],
        ),
        patch(
            "chat_kit.tools.image_generation.httpx.post",
            return_value=_provider_reply(_jpeg(1216, 832)),
        ) as post,
    ):
        generate_image("make the boat yellow", _context(), images=list(lookup))

    assert post.call_args.args[0] == constants.IMAGE_EDIT_URL
    body = post.call_args.kwargs["json"]
    assert body["images"][0] == {
        "image_url": "data:image/jpeg;base64," + base64.b64encode(first.data).decode("ascii")
    }
    assert body["images"][1]["image_url"].startswith("data:image/png;base64,")
    assert len(body["images"]) == 2
    assert "size" not in body


def test_a_reference_that_is_not_a_stored_name_is_refused_before_any_money_is_spent(key):
    ctx = _context()
    with patch("chat_kit.tools.image_generation.httpx.post") as post:
        result = generate_image("x", ctx, images=["../etc/passwd"])

    post.assert_not_called()
    assert result.startswith("Error:")
    assert "not a stored image name" in result
    assert ctx.charges == []


def test_a_name_without_its_extension_is_told_what_a_name_looks_like(key):
    """A model drops the `.png` from a real name; the refusal says it is part of it."""
    with patch("chat_kit.tools.image_generation.httpx.post") as post:
        result = generate_image("x", _context(), images=["a" * 32])

    post.assert_not_called()
    assert "`.png` or `.jpg`" in result


def test_a_reference_that_is_gone_says_to_list_the_images(key):
    with (
        patch("chat_kit.tools.image_generation.image_store.get", return_value=None),
        patch("chat_kit.tools.image_generation.httpx.post") as post,
    ):
        result = generate_image("x", _context(), images=["1" * 32 + ".jpg"])

    post.assert_not_called()
    assert "no image named" in result
    assert "list_images" in result


def test_too_many_references_are_refused(key):
    too_many = ["1" * 32 + ".jpg"] * (constants.MAX_REFERENCE_IMAGES + 1)
    result = generate_image("x", _context(), images=too_many)
    assert result.startswith(f"Error: at most {constants.MAX_REFERENCE_IMAGES}")


def test_a_provider_error_reaches_the_model_with_its_detail(key):
    """A 400 says what was wrong in a sentence; the model can fix it and retry."""
    reply = SimpleNamespace(
        status_code=400,
        text='{"error": {"message": "Requested resolution is below the current minimum"}}',
        json=dict,
    )
    ctx = _context()
    with patch("chat_kit.tools.image_generation.httpx.post", return_value=reply) as post:
        result = generate_image("x", ctx, width=512, height=512)

    post.assert_called_once()  # a 4xx is about the request; asking again changes nothing
    assert result.startswith("Error: the image provider answered 400")
    assert "minimum" in result
    assert ctx.charges == []
    assert ctx.shared == []


def test_a_server_error_is_retried_once(key, kept):
    """A fifth of the probe's calls answered 500 and succeeded unchanged next time."""
    replies = [_provider_reply(b"", status_code=500), _provider_reply(_jpeg(64, 64))]
    with patch("chat_kit.tools.image_generation.httpx.post", side_effect=replies) as post:
        result = generate_image("x", _context())

    assert post.call_count == 2
    assert result.startswith("Made a 64x64 image")


def test_a_server_error_twice_is_given_up_on(key):
    ctx = _context()
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(b"", status_code=500),
    ) as post:
        result = generate_image("x", ctx)

    assert post.call_count == constants.IMAGE_GENERATION_ATTEMPTS
    assert result.startswith("Error: the image provider answered 500")
    assert ctx.charges == []


def test_without_a_provider_key_the_tool_says_so(monkeypatch):
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "openai", "")
    with patch("chat_kit.tools.image_generation.httpx.post") as post:
        result = generate_image("x", _context())
    post.assert_not_called()
    assert "not available" in result


def test_without_a_bucket_nothing_is_paid_for(key, monkeypatch):
    """A picture with nowhere to go is still billed by the provider - so do not ask."""
    monkeypatch.setattr(constants, "IMAGES_BUCKET", "")
    with patch("chat_kit.tools.image_generation.httpx.post") as post:
        result = generate_image("x", _context())
    post.assert_not_called()
    assert "nowhere to keep" in result


def test_the_tool_is_gated_behind_its_skill_like_every_deferred_tool():
    """Called before the skill is loaded, the model gets the body instead."""
    ctx = _context(loaded=())
    with (
        patch.object(conversations, "add_skill"),
        patch("chat_kit.tools.image_generation.httpx.post") as post,
    ):
        result = run_tool(ToolCall(id="1", name="generate_image", arguments={"prompt": "x"}), ctx)

    post.assert_not_called()
    assert "was not loaded" in result.content
    assert ctx.skills == ["images"]


# --- list_images ---


def test_list_images_names_uploads_and_generations_oldest_first():
    messages = [
        {
            "role": "user",
            "images": [
                {"name": "1" * 32 + ".png", "file_name": "shot.png", "width": 640, "height": 480}
            ],
        },
        {
            "role": "assistant",
            "segments": [
                {"type": "text", "text": "Here you go."},
                {
                    "type": "image",
                    "name": "2" * 32 + ".jpg",
                    "width": 1216,
                    "height": 832,
                    "prompt": "a red boat",
                },
            ],
        },
    ]
    with patch.object(conversations, "get_messages", return_value=messages):
        listed = list_images(_context())

    lines = listed.splitlines()
    assert lines[1] == f"- `{'1' * 32}.png` - 640x480, uploaded by the user as shot.png"
    assert lines[2] == f"- `{'2' * 32}.jpg` - 1216x832, generated from: a red boat"


def test_list_images_on_a_conversation_without_any_says_so():
    with patch.object(conversations, "get_messages", return_value=[{"role": "user"}]):
        assert "no images" in list_images(_context())


# --- The bill ---


class _FakeModel:
    id = "test/model"

    @staticmethod
    def cost(prompt_tokens, completion_tokens, cached_prompt_tokens=0, cache_write_tokens=0):
        return prompt_tokens * 1e-6 + completion_tokens * 1e-5


def test_what_a_tool_spent_is_billed_with_the_message():
    """
    The image cost reaches the same three places a model call's does: the
    message's cost, the user's usage, and - through the return - the spend cap.
    """
    with (
        patch("chat_kit.routes.stream.conversations.add_message") as add_message,
        patch("chat_kit.routes.stream.User.get_by_id") as get_user,
    ):
        cost = _persist(
            conversation_id="c1",
            user_id="u1",
            model=_FakeModel,
            segments=[{"type": "text", "text": "Done."}],
            usage=Usage(prompt_tokens=1000, completion_tokens=100),
            tool_cost=0.03,
        )

    assert cost == pytest.approx(0.001 + 0.001 + 0.03)
    assert add_message.call_args.kwargs["cost"] == pytest.approx(cost)
    billed = get_user.return_value.record_usage.call_args.args
    assert billed[2] == pytest.approx(cost)


def test_an_image_segment_does_not_disturb_the_flattened_text():
    """The card is display; what re-enters the model's context is the prose."""
    from chat_kit.turn import _segment_text

    segments = [
        {"type": "text", "text": "Here is the boat."},
        {"type": "image", "name": "x.jpg", "width": 1, "height": 1, "prompt": "boat"},
        {"type": "text", "text": "Want it changed?"},
    ]
    assert _segment_text(segments, "text") == "Here is the boat.\n\nWant it changed?"


# --- The picture goes back to a model that can see it (research/0041) ---


def _seen_context() -> ToolContext:
    return ToolContext(
        user_id="u1",
        username="lachlan",
        conversation_id="c1",
        skills=["images"],
        images_visible=True,
    )


def test_a_vision_model_is_handed_the_picture_with_the_result(key, kept):
    ctx = _seen_context()
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(_jpeg(64, 64)),
    ):
        result = generate_image("a red boat", ctx)

    assert len(ctx.returned_images) == 1
    assert ctx.returned_images[0] == ImageContent(media_type=kept[0].media_type, data=kept[0].data)
    assert "attached here so you can see it" in result
    assert "you are not shown it" not in result
    # The user's card is unchanged by the model also seeing it.
    assert ctx.shared[0]["type"] == "image"


def test_a_vision_model_is_sent_a_copy_at_the_upload_ceiling(key, kept):
    """
    The kept picture can be 3840 wide; the model is sent it like an upload,
    because it would downsample it anyway and the bytes ride every iteration.
    """
    ctx = _seen_context()
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(_jpeg(3840, 2160)),
    ):
        generate_image("big", ctx, width=3840, height=2160)

    assert (kept[0].width, kept[0].height) == (3840, 2160)
    with Image.open(io.BytesIO(ctx.returned_images[0].data)) as seen:
        assert max(seen.size) == constants.MAX_IMAGE_EDGE


def test_a_text_only_model_is_told_rather_than_shown(key, kept):
    """
    A picture sent to a model that cannot see it is a provider error, not a
    no-op (research/0038), so the flag is the only thing that decides.
    """
    ctx = _context()
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(_jpeg(64, 64)),
    ):
        result = generate_image("a red boat", ctx)

    assert ctx.returned_images == []
    assert "you are not shown it" in result


def test_run_tool_carries_the_picture_on_the_result_and_only_that_result(key, kept):
    """
    The queue is drained into the ToolResult, and cleared before the next tool
    runs - a picture must never attach itself to a later, unrelated result.
    """
    ctx = _seen_context()
    with patch(
        "chat_kit.tools.image_generation.httpx.post",
        return_value=_provider_reply(_jpeg(64, 64)),
    ):
        made = run_tool(
            ToolCall(
                id="t1",
                name="use_skill_tool",
                arguments={"name": "generate_image", "arguments": {"prompt": "a boat"}},
            ),
            ctx,
        )
    listed = run_tool(
        ToolCall(id="t2", name="use_skill_tool", arguments={"name": "list_images"}),
        ctx,
    )

    assert len(made.images) == 1
    assert made.images[0].media_type == images.JPEG
    assert listed.images == ()


def _turn_with_picture() -> list[ChatMessage]:
    picture = ImageContent(media_type=images.JPEG, data=b"jpegbytes")
    return [
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="t1", name="use_skill_tool", arguments={}),),
        ),
        ChatMessage(
            role="tool",
            content="",
            tool_results=(
                ToolResult(
                    call_id="t1", name="use_skill_tool", content="Made it.", images=(picture,)
                ),
            ),
        ),
    ]


def test_anthropic_puts_the_picture_inside_the_tool_result_block():
    from chat_kit.llm.anthropic_client import _to_api_messages

    payload = _to_api_messages(_turn_with_picture())

    block = payload[1]["content"][0]
    assert block["type"] == "tool_result"
    assert [part["type"] for part in block["content"]] == ["text", "image"]
    assert block["content"][0]["text"] == "Made it."
    assert block["content"][1]["source"]["media_type"] == images.JPEG


def test_openai_puts_the_picture_in_a_user_turn_after_the_tool_message():
    """
    A `tool` message's content is text only on this protocol, so the picture
    follows it as a user turn that says what it is.
    """
    from chat_kit.llm.openai_client import _to_api_messages

    payload = _to_api_messages("sys", _turn_with_picture())

    assert [m["role"] for m in payload] == ["system", "assistant", "tool", "user"]
    assert payload[2]["content"] == "Made it."
    parts = payload[3]["content"]
    assert parts[0]["type"] == "image_url"
    assert parts[0]["image_url"]["url"].startswith(f"data:{images.JPEG};base64,")
    assert "tool result" in parts[1]["text"]


def test_a_result_without_a_picture_is_still_a_plain_string():
    """The payload for every existing conversation is byte-for-byte what it was."""
    from chat_kit.llm.anthropic_client import _to_api_messages as to_anthropic
    from chat_kit.llm.openai_client import _to_api_messages as to_openai

    turn = [
        ChatMessage(
            role="tool",
            content="",
            tool_results=(ToolResult(call_id="t1", name="fetch_url", content="text"),),
        )
    ]
    assert to_anthropic(turn)[0]["content"][0]["content"] == "text"
    assert [m["role"] for m in to_openai("sys", turn)] == ["system", "tool"]


def test_the_dispatcher_strips_a_tool_picture_for_a_model_that_cannot_see():
    from chat_kit import llm
    from chat_kit.llm.models import ModelSpec, Provider

    blind = ModelSpec(
        id="test/blind",
        display_name="Blind",
        provider=Provider.DEEPINFRA,
        api_model_name="blind",
        prompt_price_per_mtok=1.0,
        completion_price_per_mtok=1.0,
        supports_tools=True,
    )
    with patch.object(llm.openai_client, "stream_completion", return_value=iter(())) as call:
        llm.stream_completion(blind, "sys", _turn_with_picture(), temperature=1.0)

    sent = call.call_args.args[2]
    assert sent[1].tool_results[0].images == ()
    assert sent[1].tool_results[0].content == "Made it."
