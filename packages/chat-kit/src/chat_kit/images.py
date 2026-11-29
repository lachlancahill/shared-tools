"""
Images the user attaches: prepared for a model, and kept for the conversation.

An image is the one kind of attachment that cannot become text. Until this
module existed an uploaded picture reached the model as `could not read: this is
a PNG image` and nothing else. Now it is decoded, shrunk, re-encoded, and sent
to the model as an image block - and written to the workspace bucket so that
every later turn of the conversation can be sent it again, because the model
sees only what is in the request.

Three decisions live here. See research/0038.

**Every image is re-encoded, never stored raw.** Pillow decodes it, applies the
EXIF rotation, fits it inside MAX_IMAGE_EDGE and writes it out again. That is
what bounds the size (a phone photo is 4-12 MB and a model is sent a few hundred
KB), strips the EXIF block and the GPS position that lives in it, and turns a
GIF into its first frame - which is all a model would look at anyway. It is also
what makes the bytes *ours*: only Pillow's output is ever written under this
prefix, so the route can serve them inline as `image/png` or `image/jpeg` where
every other user file is a forced `application/octet-stream` download (research/
0025). The XSS that rule prevents needs a file whose bytes the attacker chose,
and nothing here keeps such a file.

**They live in their own bucket, not in the workspace.** The sandbox syncs
`workspaces/{id}/` in both directions and its push mirrors deletions, so an image
kept there would vanish from the conversation's history the moment model-authored
code ran `rm -rf` in the wrong place - silently. `IMAGES_BUCKET` is read by the
app alone, and is shared by every environment because the database is
(research/0044). (When the code environment is on, the *original* upload is staged into
the workspace as well, as every attachment is - that copy is the model's to use
and to lose.)

**A file's name is a UUID we generate.** So a stored name is never the user's,
the route can refuse anything that does not look like one, and the same picture
attached twice is two objects rather than one overwritten. It is also the handle
an edit refers to: a picture the image model makes (tools/image_generation.py,
research/0040) comes through `prepare` and `store` exactly like an upload, so
the prefix holds both and the invariant above covers both.
"""

import io
import logging
import re
import uuid
from dataclasses import dataclass

from chat_kit import constants, workspace_files
from chat_kit.llm.base import ImageContent

logger = logging.getLogger(__name__)

PREFIX = "images"

# The only two things this module writes, and therefore the only content types
# the image route will ever serve. Lossless for screenshots and anything with
# transparency, JPEG for photographs.
PNG = "image/png"
JPEG = "image/jpeg"
EXTENSIONS = {PNG: "png", JPEG: "jpg"}

# A stored name is `<uuid hex>.<png|jpg>`, generated here; anything else in the
# URL is refused before storage is asked. Tighter than the workspace's
# containment check because nothing legitimate ever needs more.
_STORED_NAME = re.compile(r"^[0-9a-f]{32}\.(png|jpg)$")


@dataclass(frozen=True)
class PreparedImage:
    """An image as the model will be sent it, plus what it was shrunk from."""

    data: bytes
    media_type: str
    width: int
    height: int
    source_format: str
    source_width: int
    source_height: int

    @property
    def resized(self) -> bool:
        return (self.width, self.height) != (self.source_width, self.source_height)


def prepare(raw: bytes, max_edge: int = constants.MAX_IMAGE_EDGE) -> PreparedImage:
    """
    Decode an image, fit it inside `max_edge` and re-encode it.

    Raises whatever Pillow raises on bytes that are not a decodable image - a
    truncated file, an unsupported format (HEIC, without a plugin), a bomb. The
    caller turns that into a note on the attachment, the same bargain a damaged
    PDF gets.

    `max_edge` is MAX_IMAGE_EDGE for an upload, which is going to be *sent* to a
    model that would downsample it to that anyway. A generated image is kept for
    the user at the size it was made, so the generate_image tool passes the
    generator's own ceiling for the kept copy - and the default for the copy a
    vision model is shown, which is sent like an upload.
    """
    # Lazy for the usual reason (research/0010): most requests carry no image,
    # and Pillow is a real import.
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(raw)) as source:
        source_format = source.format or "unknown"
        source_width, source_height = source.size
        # Re-encoding drops the EXIF block, and the orientation tag with it - so
        # the rotation it describes has to be baked into the pixels first, or a
        # portrait phone photo arrives on its side.
        image = ImageOps.exif_transpose(source)
        # PNG keeps rendered text crisp and is the only one of the two that can
        # hold transparency; everything else is a photograph and JPEG is a
        # tenth the size.
        keep_png = source_format in ("PNG", "GIF") or image.has_transparency_data
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")

    # In place, aspect-preserving, and only ever shrinks - a small image is left
    # at its own size rather than blown up to the ceiling.
    image.thumbnail((max_edge, max_edge))

    buffer = io.BytesIO()
    if keep_png:
        image.save(buffer, format="PNG", optimize=True)
        media_type = PNG
    else:
        image.save(buffer, format="JPEG", quality=constants.IMAGE_JPEG_QUALITY, optimize=True)
        media_type = JPEG

    return PreparedImage(
        data=buffer.getvalue(),
        media_type=media_type,
        width=image.width,
        height=image.height,
        source_format=source_format,
        source_width=source_width,
        source_height=source_height,
    )


def bucket():
    """The images bucket - one for every environment, see constants.IMAGES_BUCKET."""
    return workspace_files.storage_client().bucket(constants.IMAGES_BUCKET)


def is_stored_name(name: str) -> bool:
    """Whether this is the shape of a name this module would have generated."""
    return bool(_STORED_NAME.match(name))


def object_name(conversation_id: str, name: str) -> str:
    """The GCS object name for one stored image, or refuse a name we did not make."""
    if not workspace_files.SAFE_ID.match(conversation_id or ""):
        raise ValueError(f"Unusable conversation id: {conversation_id!r}")
    if not _STORED_NAME.match(name or ""):
        raise ValueError(f"Not a stored image name: {name!r}")
    return f"{PREFIX}/{conversation_id}/{name}"


def store(conversation_id: str, image: PreparedImage) -> str:
    """
    Keep a prepared image for the conversation, returning its stored name.

    Raises when there is no bucket or the write fails; the caller records that
    on the attachment rather than failing the message, because the bytes are
    still in hand for *this* turn and only later turns lose the picture.
    """
    if not constants.IMAGES_BUCKET:
        raise RuntimeError("No images bucket is configured.")

    name = f"{uuid.uuid4().hex}.{EXTENSIONS[image.media_type]}"
    blob = bucket().blob(object_name(conversation_id, name))
    blob.upload_from_string(image.data, content_type=image.media_type)
    logger.info("Kept image %s (%d bytes) for %s", name, len(image.data), conversation_id)
    return name


def get(conversation_id: str, name: str):
    """
    The blob for one stored image, or None if there is no such object.

    Raises ValueError for a name this module would not have produced. The route
    answers both the same way, as the download route does (research/0025).
    """
    object_ = object_name(conversation_id, name)
    if not constants.IMAGES_BUCKET:
        return None
    return bucket().get_blob(object_)


def load(conversation_id: str, name: str) -> ImageContent | None:
    """
    Read a stored image back for the model, or None if it is gone.

    None rather than an exception because this runs while the history is being
    rebuilt for a turn: a picture that has disappeared from the bucket should
    cost the conversation that picture, not every future reply.
    """
    blob = get(conversation_id, name)
    if blob is None:
        logger.warning("Image %s for %s is missing from the bucket", name, conversation_id)
        return None
    return ImageContent(media_type=blob.content_type, data=blob.download_as_bytes())
