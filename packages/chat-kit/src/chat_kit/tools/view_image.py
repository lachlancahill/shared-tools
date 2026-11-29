"""
`view_image`: a model that can see looks at a picture in the workspace (research/0074, R7).

Before this, the only way to read a photographed page in the workspace was `read_photo`,
which sends it to a cheaper OCR model and returns text - so highlighting, handwriting,
layout and diagrams were lost, and a model that could see wrote colour-mask scripts to
guess what was highlighted. This hands the picture itself to the model, the way
`check_dashboard` and `generate_image` already do (0041): shrunk by `images.prepare`, put
on `ToolContext.returned_images`, and attached to the tool result by `run_tool`.

It is a code tool, not a skill: it costs nothing until called and needs no opt-in. The
read goes through `workspace_files.get`, the same boundary `read_photo` uses, so a path
cannot leave this conversation's (or project's) workspace.
"""

import logging

from chat_kit import constants, workspace_files

# Aliased for the reason tools/image_generation.py gives.
from chat_kit import images as image_store
from chat_kit.llm.base import ImageContent
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

VIEW_IMAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path of an image in the workspace, relative to its root.",
        },
    },
    "required": ["path"],
}


def view_image(path: str, context: ToolContext) -> str:
    """Attach one workspace image to this result for the model to look at."""
    if not context.images_visible:
        return context.fail(
            "This model cannot see images, so view_image cannot show it one. Where the "
            "project has opted in to photo OCR, read_photo reads the text in a picture; "
            "otherwise tell the user you cannot see it."
        )

    missing = (
        f"There is no image at `{path}`. Give a path relative to the workspace root, such as "
        "`uploads/page.jpg`; list_files shows what is there."
    )
    try:
        blob = workspace_files.get(context.workspace_id, path)
    except ValueError:
        return context.fail(missing)
    if blob is None:
        return context.fail(missing)
    if blob.size > constants.MAX_ATTACHMENT_BYTES:
        return context.fail(f"`{path}` is too large to open as an image.")

    try:
        seen = image_store.prepare(blob.download_as_bytes())
    except Exception:  # boundary: workspace bytes of any shape; Pillow raises many types
        logger.info("view_image could not decode %s", path, exc_info=True)
        return context.fail(
            f"`{path}` is not an image this tool can open (JPEG, PNG, GIF or WebP). A PDF "
            "page or a photo inside an archive has to be extracted to an image first."
        )

    context.returned_images.append(ImageContent(media_type=seen.media_type, data=seen.data))
    size = f"{seen.source_width}x{seen.source_height}"
    shrunk = f", shown at {seen.width}x{seen.height}" if seen.resized else ""
    return f"`{path}` ({size}{shrunk}) is attached. Look at it."
