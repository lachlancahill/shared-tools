"""
Images on their way to the model, back out of storage, and onto the page.

What the attachment tests do not cover: how each provider is sent an image,
that a model which cannot see images is never sent one (DeepInfra answers that
with a 405, not by ignoring it), that a picture attached in an earlier turn is
read back for the next one, that it is deleted with the conversation, and that
the route serving it inline refuses anything that is not a name we generated.

See research/0038.
"""

import base64
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from chat_kit import images
from chat_kit.data import conversations
from chat_kit.data.users import User
from chat_kit.llm import ChatMessage, ImageContent, anthropic_client, openai_client
from chat_kit.llm.models import ALL_MODELS, ModelSpec, Provider

CONVERSATION_ID = "conv-1"
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake"
STORED = f"{'a' * 32}.png"


def picture() -> ImageContent:
    return ImageContent(media_type=images.PNG, data=PNG_BYTES)


def make_user(user_id: str = "u1") -> User:
    return User({"id": user_id, "username": "lachlan", "password": "x", "usage_cap": 0.0})


# --- The provider payloads ---


def test_anthropic_sends_image_blocks_before_the_text():
    payload = anthropic_client._to_api_messages(
        [ChatMessage(role="user", content="what is this?", images=(picture(),))]
    )

    assert payload == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(PNG_BYTES).decode(),
                    },
                },
                {"type": "text", "text": "what is this?"},
            ],
        }
    ]


def test_openai_sends_a_data_url_before_the_text():
    payload = openai_client._to_api_messages(
        "sys", [ChatMessage(role="user", content="what is this?", images=(picture(),))]
    )

    assert payload[1] == {
        "role": "user",
        "content": [
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()
                },
            },
            {"type": "text", "text": "what is this?"},
        ],
    }


def test_a_turn_without_images_is_still_a_plain_string():
    """The payload for every existing conversation is byte-for-byte what it was."""
    assert anthropic_client._to_api_messages([ChatMessage(role="user", content="hi")]) == [
        {"role": "user", "content": "hi"}
    ]
    assert openai_client._to_api_messages("sys", [ChatMessage(role="user", content="hi")])[1] == {
        "role": "user",
        "content": "hi",
    }


# --- The guard ---


def _spec(supports_images: bool) -> ModelSpec:
    return ModelSpec(
        id="test/model",
        display_name="Test",
        provider=Provider.DEEPINFRA,
        api_model_name="test",
        prompt_price_per_mtok=1.0,
        completion_price_per_mtok=1.0,
        supports_images=supports_images,
    )


def test_images_are_stripped_for_a_model_that_cannot_see_them():
    """
    A conversation can move to such a model after the pictures were attached,
    and on DeepInfra sending one is a 405 on the whole request.
    """
    from chat_kit import llm

    with patch.object(llm.openai_client, "stream_completion", return_value=iter(())) as call:
        llm.stream_completion(
            _spec(supports_images=False),
            "sys",
            [ChatMessage(role="user", content="look", images=(picture(),))],
            temperature=1.0,
        )

    sent = call.call_args.args[2]
    assert sent[0].images == ()
    assert sent[0].content == "look"


def test_images_reach_a_model_that_can_see_them():
    from chat_kit import llm

    with patch.object(llm.openai_client, "stream_completion", return_value=iter(())) as call:
        llm.stream_completion(
            _spec(supports_images=True),
            "sys",
            [ChatMessage(role="user", content="look", images=(picture(),))],
            temperature=1.0,
        )

    assert call.call_args.args[2][0].images == (picture(),)


def test_every_registered_model_has_the_flag_decided():
    """
    The default is False so an unprobed model loses images rather than
    requests; this pins that the ones measured to see images say so, and that
    the ones measured to refuse them do not.
    """
    by_id = {m.id: m.supports_images for m in ALL_MODELS}
    assert by_id["anthropic/claude-sonnet-5-5"] is True
    assert by_id["deepinfra/zai-org/GLM-5.3-Flash"] is True
    assert by_id["deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1017"] is True
    assert by_id["deepinfra/zai-org/GLM-5.3"] is False
    assert by_id["deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813"] is False


# --- Reading them back for the next turn ---


class _Doc:
    def __init__(self, data: dict, id: str = "m1"):
        self._data = data
        self.id = id

    def to_dict(self) -> dict:
        return self._data


def _history(records: list[dict]):
    """A Firestore query yielding one user message carrying `records`."""
    return _messages([{"role": "user", "content": "look", "images": records}])


def _messages(rows: list[dict]):
    """A Firestore query yielding `rows` as the conversation's messages."""
    docs = [_Doc(row) for row in rows]
    query = SimpleNamespace()
    query.stream = lambda: iter(docs)
    chain = SimpleNamespace()
    chain.order_by = lambda *a, **k: query
    db = SimpleNamespace()
    db.collection = lambda *_: SimpleNamespace(
        document=lambda *_: SimpleNamespace(collection=lambda *_: chain)
    )
    return db


def test_stored_images_are_loaded_back_for_a_model_that_can_see_them():
    with (
        patch("chat_kit.data.conversations.get_db", return_value=_history([{"name": STORED}])),
        patch("chat_kit.data.conversations.images.load", return_value=picture()) as load,
    ):
        history = conversations.get_context_messages(CONVERSATION_ID, include_images=True)

    load.assert_called_once_with(CONVERSATION_ID, STORED)
    assert history[0].images == (picture(),)
    # The picture rides beside the text, not in place of it. Loading one into a
    # variable called `content` used to overwrite the message's words, and the
    # next turn in any conversation with a picture died in fits_context
    # (debug/2026-11-08-second-message-with-images).
    assert history[0].content == "look"


def test_stored_images_are_not_read_for_a_model_that_cannot():
    """A few hundred kilobytes per picture, read to be thrown away, is what the flag saves."""
    with (
        patch("chat_kit.data.conversations.get_db", return_value=_history([{"name": STORED}])),
        patch("chat_kit.data.conversations.images.load") as load,
    ):
        history = conversations.get_context_messages(CONVERSATION_ID, include_images=False)

    assert not load.called
    assert history[0].images == ()
    assert history[0].content == "look"


def test_a_picture_gone_from_the_bucket_costs_only_that_picture():
    with (
        patch("chat_kit.data.conversations.get_db", return_value=_history([{"name": STORED}])),
        patch("chat_kit.data.conversations.images.load", return_value=None),
    ):
        history = conversations.get_context_messages(CONVERSATION_ID, include_images=True)

    assert history[0].images == ()


def test_a_turn_that_drew_a_picture_says_so_in_the_history():
    """
    Without the record, a long image chat teaches the model to describe pictures
    instead of drawing them, and to invent names for the ones it edits
    (research/0059).
    """
    drawn = {"type": "image", "name": STORED, "width": 1024, "height": 768, "prompt": "a cat"}
    rows = [
        {"role": "user", "content": "draw a cat"},
        {"role": "assistant", "content": "Here it is.", "segments": [drawn]},
        # An answer that was only a picture has no text, and is kept for its record.
        {"role": "assistant", "content": "", "segments": [drawn]},
        {"role": "assistant", "content": "No picture here.", "segments": []},
    ]
    with patch("chat_kit.data.conversations.get_db", return_value=_messages(rows)):
        history = conversations.get_context_messages(CONVERSATION_ID, include_images=False)

    record = (
        f"[The app's record, not part of the reply: generate_image made `{STORED}` "
        "(1024x768) from: a cat]"
    )
    assert [m.content for m in history] == [
        "draw a cat",
        f"Here it is.\n\n{record}",
        record,
        "No picture here.",
    ]


def test_deleting_a_conversation_deletes_its_images_too():
    """
    Leftover pictures are a privacy problem, not a tidiness one. And they are in
    a bucket of their own, shared by every environment, so each prefix has to be
    listed in the bucket that holds it (research/0044).
    """
    listed: list[tuple[str, str]] = []

    class Blob:
        def __init__(self, name: str):
            self.name = name
            self.deleted = False

        def delete(self):
            self.deleted = True

    blobs = {
        ("workspaces-bucket", "workspaces/conv-1/"): [Blob("workspaces/conv-1/a.csv")],
        ("images-bucket", "images/conv-1/"): [Blob(f"images/conv-1/{STORED}")],
    }

    def bucket(name: str):
        def list_blobs(prefix: str):
            listed.append((name, prefix))
            return blobs.get((name, prefix), [])

        return SimpleNamespace(list_blobs=list_blobs)

    storage = SimpleNamespace(Client=lambda: SimpleNamespace(bucket=bucket))

    with (
        patch.object(conversations.constants, "WORKSPACE_BUCKET", "workspaces-bucket"),
        patch.object(conversations.constants, "IMAGES_BUCKET", "images-bucket"),
        patch.dict("sys.modules", {"google.cloud.storage": storage}),
        patch("google.cloud.storage", storage, create=True),
    ):
        conversations._delete_files(CONVERSATION_ID)

    assert sorted(listed) == [
        ("images-bucket", "images/conv-1/"),
        ("workspaces-bucket", "workspaces/conv-1/"),
    ]
    assert all(blob.deleted for group in blobs.values() for blob in group)


# --- The route ---


@pytest.mark.parametrize(
    "name",
    ["../other.png", "evil.html", "a" * 32, "A" * 32 + ".png", "x.svg", "", STORED + "/"],
)
def test_a_name_we_did_not_make_is_refused(name):
    """Only `<uuid hex>.<png|jpg>` is ever written, so anything else is refused unseen."""
    with pytest.raises(ValueError):
        images.object_name(CONVERSATION_ID, name)


def test_a_stored_name_resolves_under_the_images_prefix():
    assert images.object_name(CONVERSATION_ID, STORED) == f"images/conv-1/{STORED}"


def fetch(app, name: str = STORED):
    return app.test_client().get(f"/api/conversations/{CONVERSATION_ID}/images/{name}")


def test_another_users_conversation_is_a_404(app):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=None),
        patch("chat_kit.routes.chat.images.get") as get_blob,
    ):
        response = fetch(app)

    assert response.status_code == 404
    assert not get_blob.called


def test_a_refused_name_is_a_404_not_a_400(app):
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=object()),
        patch("chat_kit.routes.chat.images.get", side_effect=ValueError("refused")),
    ):
        response = fetch(app, "evil.html")

    assert response.status_code == 404


class FakeBlob:
    def __init__(self, data: bytes, content_type: str):
        self._data = data
        self.size = len(data)
        self.content_type = content_type

    def open(self, mode: str):
        import io

        return io.BytesIO(self._data)


def test_an_image_is_served_inline_with_its_own_type(app):
    """
    The one place a user-supplied file is served as anything but a download,
    and safe only because the bytes are Pillow's, not the user's.
    """
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=object()),
        patch("chat_kit.routes.chat.images.get", return_value=FakeBlob(PNG_BYTES, "image/png")),
    ):
        response = fetch(app)

    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.data == PNG_BYTES
    assert "attachment" not in response.headers.get("Content-Disposition", "")
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_an_object_of_any_other_type_is_treated_as_absent(app):
    """Belt and braces: even a stray object under the prefix cannot be served as HTML."""
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=object()),
        patch("chat_kit.routes.chat.images.get", return_value=FakeBlob(b"<html>", "text/html")),
    ):
        response = fetch(app)

    assert response.status_code == 404
