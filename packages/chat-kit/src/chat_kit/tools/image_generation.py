"""
Making pictures, and changing them: the tools the `images` skill carries.

One model does both. OpenAI's GPT Image draws what a prompt describes, and given
existing images it draws a new one that keeps what they show and changes what
the prompt asks - so "edit this" is the same tool as "draw this" with a
reference attached, and there is one tool rather than two. The provider splits
them into two endpoints; which one is called follows from whether references
were given. `list_images` is the other tool: the names of every picture in the
conversation, for a model that has lost track of one from an earlier turn.

Three decisions live here. See research/0040, and 0043 for the move from FLUX
on DeepInfra to OpenAI.

**The result is re-encoded and kept beside the uploads.** The provider's bytes
go through `images.prepare` and into `images/{conversation_id}/`, exactly as an
attachment does - so the invariant the inline image route rests on (every object
under that prefix is Pillow's output, research/0038) holds without an exception,
and the route that already serves uploads serves these. The picture is kept at
the size it was made rather than shrunk to the upload ceiling: it is for the
user to look at.

**A model that can see images is shown what it made; one that cannot is
told.** The picture goes to the timeline through the same hand-off queue a
shared file uses either way. For a model with `supports_images` a copy fitted
to the upload ceiling also goes back with the tool result, so the model can
check the picture against the request before it replies. That costs its tokens
on every later iteration of the turn, which is why it is not done for later
*turns*: the stored message re-enters the context as text alone (research/0041).

**Every call is billed.** The response reports its token usage, priced by the
constants, and that goes on the ToolContext for the stream route to add to the
message's cost, the user's usage and the spend cap - the same money as a model
call.
"""

import base64
import logging

import httpx

from chat_kit import constants

# Aliased because the tool's own `images` argument - the reference names, spelled
# the way the model sees them - would otherwise shadow the module.
from chat_kit import images as image_store
from chat_kit.data import conversations
from chat_kit.llm.base import ImageContent
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

GENERATE_IMAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "prompt": {
            "type": "string",
            "description": (
                "What the finished picture shows, as plain descriptive sentences. For an "
                "edit, the change to make and what to keep."
            ),
        },
        "images": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                f"Stored names of up to {constants.MAX_REFERENCE_IMAGES} existing images to "
                "work from - the `stored as` name in an upload's <file> note, or the name a "
                "previous generation returned. Leave out to draw from the prompt alone."
            ),
        },
        "width": {
            "type": "number",
            "description": (
                "Width in pixels. Give both width and height, or neither: left out, the "
                "picture's shape follows the prompt, or the first reference when editing."
            ),
        },
        "height": {
            "type": "number",
            "description": "Height in pixels. See width.",
        },
    },
    "required": ["prompt"],
}

LIST_IMAGES_SCHEMA = {"type": "object", "properties": {}}


def _snap(value: int) -> int:
    """
    An edge rounded down to a multiple of 16.

    Anything else is a 400 from the endpoint, and a model asking for 1000x700
    wants a picture of about that shape, not an error. The provider's other
    limits are left to it: its refusal names them (research/0043).
    """
    return value - value % constants.IMAGE_EDGE_STEP


def _reference(conversation_id: str, name: str) -> tuple[bytes, str] | str:
    """
    One reference image's bytes and media type, or the sentence saying why not.

    Looked up in the bucket by its stored name, which is what the model was given
    and what the object is keyed by, so no query is needed and a name from
    another conversation simply is not there.
    """
    try:
        blob = image_store.get(conversation_id, name)
    except ValueError:
        return (
            # The extension is named because a model drops it: three of the
            # refusals behind suggestion 8424d010 were real names without it.
            f"`{name}` is not a stored image name. A stored name is 32 hex characters "
            "and its extension, `.png` or `.jpg`, exactly as written. Use the `stored as` "
            "name from the image's <file> note, the name a previous generation returned, "
            "or list_images to see every image in this conversation."
        )
    if blob is None:
        return (
            f"There is no image named `{name}` in this conversation. Call list_images to "
            "see the ones there are."
        )
    return blob.download_as_bytes(), blob.content_type


def _cost(usage: dict) -> float:
    """What a call cost in dollars, from the token usage it reported."""
    prices = constants.IMAGE_PRICES_PER_MTOK
    details = usage["input_tokens_details"]
    return (
        details["text_tokens"] * prices["text_input"]
        + details["image_tokens"] * prices["image_input"]
        + usage["output_tokens"] * prices["image_output"]
    ) / 1_000_000


def _post(url: str, body: dict) -> httpx.Response:
    """
    POST to the image endpoint, retrying once on a server error.

    A 5xx was a fifth of the probe's calls and went away on the next attempt
    (research/0043); a 4xx is about the request and is returned at once.
    """
    for attempt in range(1, constants.IMAGE_GENERATION_ATTEMPTS + 1):
        response = httpx.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {constants.PROVIDER_API_KEYS['openai']}"},
            timeout=constants.IMAGE_GENERATION_TIMEOUT_SECONDS,
        )
        if response.status_code < 500:
            return response
        logger.warning(
            "Image generation attempt %d answered %s: %s",
            attempt,
            response.status_code,
            response.text[:500],
        )
    return response


def generate_image(
    prompt: str,
    context: ToolContext,
    images: list[str] | None = None,
    width: float | None = None,
    height: float | None = None,
) -> str:
    """
    Make a picture from a prompt, and from any reference images, for the user.

    Returns text for the model - what was made, its stored name for a later
    edit, what it cost - and queues the picture for the timeline on the context.
    Every failure short of a network error is a sentence the model can act on.
    """
    if not constants.PROVIDER_API_KEYS["openai"]:
        return context.fail(
            "Error: image generation is not available - no provider key is configured."
        )
    # Checked before the call, not after: a picture with nowhere to go is paid
    # for all the same. This is every local run (research/0038).
    if not constants.IMAGES_BUCKET:
        return context.fail(
            "Error: image generation is not available - there is nowhere to keep the picture."
        )

    names = [name for name in (images or []) if name]
    if len(names) > constants.MAX_REFERENCE_IMAGES:
        return context.fail(
            f"Error: at most {constants.MAX_REFERENCE_IMAGES} reference images can be given."
        )
    # Falsy rather than None: the validator lets an optional argument through as
    # "" or null, and a model pads them out.
    if bool(width) != bool(height):
        return context.fail("Error: give both width and height, or neither.")

    body: dict = {
        "model": constants.IMAGE_MODEL,
        "prompt": prompt,
        "quality": constants.IMAGE_QUALITY,
        "output_format": constants.IMAGE_OUTPUT_FORMAT,
    }
    references: list[dict] = []
    for name in names:
        found = _reference(context.conversation_id, name)
        if isinstance(found, str):
            return context.fail(f"Error: {found}")
        data, media_type = found
        encoded = base64.b64encode(data).decode("ascii")
        references.append({"image_url": f"data:{media_type};base64,{encoded}"})
    if references:
        body["images"] = references
    # Left out, the size is the endpoint's `auto`: a shape that suits the prompt,
    # and for an edit the first reference's proportions - measured, a 1216x832
    # reference came back 1516x1037. That is why nothing here reads the
    # reference's header any more.
    if width and height:
        body["size"] = f"{_snap(int(width))}x{_snap(int(height))}"

    logger.info(
        "Generating an image (%s) with %d reference(s) for %s",
        body.get("size", "auto"),
        len(references),
        context.conversation_id,
    )
    url = constants.IMAGE_EDIT_URL if references else constants.IMAGE_GENERATION_URL
    response = _post(url, body)
    if response.status_code != 200:
        # A 400 says what was wrong with the request in a sentence (a size off
        # the grid, below the minimum, a moderation refusal) - worth the model
        # seeing, so it can change the call and try again.
        logger.warning(
            "Image generation returned %s: %s", response.status_code, response.text[:500]
        )
        return context.fail(
            f"Error: the image provider answered {response.status_code}: {response.text[:500]}"
        )

    payload = response.json()
    # Billed before anything else can go wrong: the money is spent whether or
    # not the picture is kept.
    cost = _cost(payload["usage"])
    context.charges.append(cost)

    raw = base64.b64decode(payload["data"][0]["b64_json"])
    prepared = image_store.prepare(raw, max_edge=constants.MAX_GENERATED_IMAGE_EDGE)
    name = image_store.store(context.conversation_id, prepared)
    logger.info(
        "Generated %s (%dx%d, %d bytes, $%.4f) for %s",
        name,
        prepared.width,
        prepared.height,
        len(prepared.data),
        cost,
        context.conversation_id,
    )

    context.shared.append(
        {
            "type": "image",
            "name": name,
            "width": prepared.width,
            "height": prepared.height,
            "bytes": len(prepared.data),
            "prompt": prompt,
            "cost": cost,
        }
    )

    made = f"Made a {prepared.width}x{prepared.height} image (${cost:.4f})."
    handle = f"It is stored as `{name}` - give that name in `images` to change it."
    if context.images_visible:
        # Fitted to the upload ceiling, like anything else a model is sent: the
        # kept picture can be 3840 wide, which a model would downsample anyway
        # at the price of carrying the full bytes on every iteration.
        seen = image_store.prepare(raw)
        context.returned_images.append(ImageContent(media_type=seen.media_type, data=seen.data))
        return (
            f"{made} It is attached here so you can see it, and it is in the conversation "
            f"for the user to see. {handle} Check it against what was asked before you reply; "
            "do not show the user the stored name."
        )
    return (
        f"{made} It is in the conversation for the user to see; you are not shown it. "
        f"{handle} In your reply describe what you asked for and let the user judge the "
        "result; do not show them the stored name."
    )


def list_images(context: ToolContext) -> str:
    """
    Every image in the conversation, oldest first, with the name to edit it by.

    Read from the message documents rather than the bucket, because the messages
    are what say where each picture came from - the upload's filename, or the
    prompt that made it - which is what lets the model tell them apart.
    """
    lines: list[str] = []
    for message in conversations.get_messages(context.conversation_id):
        for record in message.get("images") or ():
            lines.append(
                f"- `{record['name']}` - {record['width']}x{record['height']}, uploaded by "
                f"the user as {record['file_name']}"
            )
        for segment in message.get("segments") or ():
            if segment.get("type") == "image":
                prompt = segment.get("prompt", "")
                lines.append(
                    f"- `{segment['name']}` - {segment['width']}x{segment['height']}, "
                    f"generated from: {prompt[:120]}"
                )
    if not lines:
        return "There are no images in this conversation yet."
    return "Images in this conversation, oldest first (the last is the most recent):\n" + "\n".join(
        lines
    )
