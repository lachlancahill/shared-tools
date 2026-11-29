"""
`read_photo`, the tool the `photo-ocr` group carries: this app's half of the shared reader.

The shared package owns the model, prompt and the bound on one call. This module owns what
it leaves to a consumer (research/0065): finding the image, the per-turn cap and the charge.
The reader is imported on first use, because its classifier costs about 80 MB of memory and
importing it would make every chat pay for a tool most never call.
"""

import logging

from chat_kit import constants, workspace_files

# Aliased for the reason tools/image_generation.py gives.
from chat_kit import images as image_store
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)


def _photo_bytes(image: str, context: ToolContext) -> bytes | str:
    """
    The named photo's bytes, or the sentence saying why not.

    A stored name is looked up under this conversation, and anything else as a path in
    this conversation's workspace, so a name cannot reach another conversation's files.
    A workspace file is capped here because model-written code can make one of any size,
    and this is the first thing that would hold it all in memory.
    """
    missing = (
        f"There is no image named `{image}`. Use the `stored as` name from an image's <file> "
        "note, or a workspace path such as `uploads/page.jpg`; list_files shows what is there."
    )
    if image_store.is_stored_name(image):
        blob = image_store.get(context.conversation_id, image)
        return blob.download_as_bytes() if blob is not None else missing
    try:
        blob = workspace_files.get(context.workspace_id, image)
    except ValueError:
        return missing
    if blob is None:
        return missing
    if blob.size > constants.MAX_ATTACHMENT_BYTES:
        return f"`{image}` is too large to read as a photo."
    return blob.download_as_bytes()


def read_photo(image: str, context: ToolContext) -> str:
    """
    Read the text in one photo and bill it with this message.

    The cap counts paid attempts, so a mistyped name does not use it up, while a failed
    call does: that is what stops a failing provider becoming a retry loop.
    """
    api_key = constants.PROVIDER_API_KEYS["deepinfra"]
    if not api_key:
        return context.fail(
            "Error: reading photos is unavailable because no DeepInfra key is configured."
        )
    if context.photo_reads_remaining[0] <= 0:
        return context.fail(
            f"You have used this turn's budget of {constants.MAX_PHOTO_READS_PER_TURN} photo "
            "reads. Do not call read_photo again this turn: answer from what you have, say "
            "which photos you did not read, and offer to continue."
        )
    raw = _photo_bytes(image, context)
    if isinstance(raw, str):
        return context.fail(raw)

    from photo_ocr.reader import UnreadablePhoto
    from photo_ocr.reader import read_photo as read

    context.photo_reads_remaining[0] -= 1
    try:
        reading = read(raw, api_key=api_key)
    except UnreadablePhoto as error:
        # Nothing was sent or charged, and the model can tell the user what to do about it.
        return context.fail(f"`{image}` could not be read: {error} Ask the user for a JPEG or PNG.")
    context.charges.append(reading.cost_usd)
    return reading.for_model()
