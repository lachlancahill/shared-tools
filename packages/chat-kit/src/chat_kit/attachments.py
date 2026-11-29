"""
Reading uploaded files, and turning them into something a model can use.

The job here is extraction, not filtering. The previous version decided whether
to *accept* a file by matching its extension against an 18-entry allowlist, and
silently dropped everything else - every PDF, every Office document, and every
file with no extension at all. This module instead tries to read whatever it is
given and always says what it got, which is the same lesson `fetch_url` learned
in research/0020 when header-based PDF detection turned out to be unreliable and
magic bytes fixed it.

Two rules follow from that, and both matter more than they look:

* **Content decides the type, not the name.** Extensions lie. `Makefile`,
  `Dockerfile` and `.gitignore` have none; `report.pdf.txt` has the wrong one.
  Magic bytes are checked first, then a UTF-8 decode is attempted, and anything
  that decodes is text.
* **Every attachment carries a note, including the ones that failed.** A file
  that could not be read still appears in the message, with the reason. That is
  what lets the model tell the user "I could not read that file" rather than
  answering as if nothing were attached - which is what the old silent-skip
  behaviour looked like from the outside, and the reason a message consisting of
  only an unreadable file came out empty and produced no response at all.
* **An image is not text, and is not pretended to be.** It is prepared for the
  model by `chat_kit.images` and travels beside the message as an image block,
  with a `<file>` note in the text saying so - or saying that the model chosen
  cannot see images, which is the case the note exists for.

See research/0023 and 0038.
"""

import io
import json
import logging
import posixpath
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import uuid4

from chat_kit import constants, docx_export, images, pdf_pages, workspace_files
from chat_kit.llm.base import ImageContent

logger = logging.getLogger(__name__)

# Where an uploaded file is put in the conversation's workspace. A directory of
# its own, so the user's files are distinguishable from what the model wrote and
# an uploaded `pyproject.toml` cannot land next to the workspace's own manifest -
# which the sandbox restores packages from.
UPLOAD_DIRECTORY = "uploads"

# The user names these files, so the name is reduced to something that is
# unambiguously one path component. `workspace_files.object_name` would refuse an
# escape regardless; this is what keeps an awkward but legitimate name working
# instead of being refused.
_UNSAFE_IN_NAME = re.compile(r"[^A-Za-z0-9._-]+")

# What an image's <file> block contains, in place of extracted text. See the
# comment in render() for why the block is not simply left empty.
IMAGE_ATTACHED_BODY = "[The image itself is attached to this message, beside the text. Look at it.]"
IMAGE_NOT_ATTACHED_BODY = (
    "[This model cannot see images. Only the filename and dimensions reached it.]"
)

PDF_MAGIC = b"%PDF-"

# Magic bytes for the image formats that are read as images. Checked before
# Pillow is asked, so a random binary is named as one rather than handed to a
# decoder that will fail on it in a less legible way.
_IMAGE_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")

WORD_DOCUMENT = "a Word document"

# How text is told to be data (`_is_data`): the first lines sampled, how few
# make a sample worth judging, and the share that must agree on a delimiter.
DATA_SAMPLE_LINES = 50
DATA_MIN_LINES = 5
DATA_LINE_SHARE = 0.9

# Magic bytes for the formats worth naming in a failure note. Being able to say
# "this is a Word document" instead of "this is not valid UTF-8" is the whole
# difference between a note the model can act on and one it cannot.
_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"RIFF", "a RIFF container (WAV or similar)"),
    (b"PK\x03\x04", "a ZIP-based file (Office document, .zip or .jar)"),
    (b"\x1f\x8b", "a gzip archive"),
    (b"\x7fELF", "a compiled binary"),
    (b"SQLite format 3\x00", "a SQLite database"),
)

# Office files are ZIP containers, told apart by a member every one of them
# has. "An Excel workbook" is what lets the model say "your workbook" and reach
# for openpyxl; "a ZIP-based file" read to the model, and to the user it told,
# like a file that had not arrived (debug/2026-10-26-project-test-run.md).
_OFFICE_MEMBERS: tuple[tuple[str, str], ...] = (
    ("xl/workbook.xml", "an Excel workbook"),
    ("word/document.xml", WORD_DOCUMENT),
    ("ppt/presentation.xml", "a PowerPoint presentation"),
)


@dataclass(frozen=True)
class Attachment:
    """
    One uploaded file, as far as we could read it.

    `text` is empty when nothing could be extracted, which is not an error - a
    scanned PDF and an image both legitimately produce no text. `note` always
    says what happened, and is what goes to the model either way.
    """

    name: str
    text: str
    note: str
    # Set when the file is an image that decoded: what the model will be sent.
    # `text` is empty in that case, and the note says what the image is.
    image: images.PreparedImage | None = None
    # What the file is, when it is a format this module names but does not read.
    # Where the file is also staged in the workspace that is not a failure - the
    # code environment can open it - so `render` describes it with this instead
    # of "could not read".
    unread_kind: str = ""
    # Whether the text is data (JSON, or a delimited table) rather than a document
    # someone wrote. With the code environment on, a large data file is a preview
    # and a path, and a document is inlined whole (research/0074, R1).
    data: bool = False


@dataclass(frozen=True)
class AttachedImage:
    """
    One image from a message, ready for both the model and the record.

    `data` goes to the model for this turn. `name` is what the record stores so
    later turns can load the same bytes back, and it is empty when the image
    could not be kept - in which case it is sent this once and never again,
    which the file's note says.
    """

    name: str
    media_type: str
    width: int
    height: int
    data: bytes
    file_name: str

    def record(self) -> dict:
        """What is stored on the message: everything but the bytes."""
        return {
            "name": self.name,
            "file_name": self.file_name,
            "media_type": self.media_type,
            "width": self.width,
            "height": self.height,
        }

    def content(self) -> ImageContent:
        return ImageContent(media_type=self.media_type, data=self.data)


@dataclass(frozen=True)
class UploadedFile:
    """
    One file on its way into a message, whether inlined or staged in GCS.

    `raw` is the whole file when it is small enough to preview, and None when it
    is not. `head` is the first few bytes of a large file, enough to identify it;
    `path` is where it already sits in the workspace. `note` is a failure the
    upload path wants said before extraction's own note.
    """

    name: str
    size: int
    raw: bytes | None = None
    path: str = ""
    head: bytes = b""
    note: str = ""

    @classmethod
    def inline(cls, name: str, raw: bytes) -> "UploadedFile":
        """A file whose bytes are already in hand - the local fallback and tests."""
        return cls(name=name, size=len(raw), raw=raw)


@dataclass(frozen=True)
class RenderedMessage:
    """
    The user's turn as it goes to the model and into storage.

    `content` is the text - attachments as `<file>` blocks, then the question -
    and is what the message document stores and what re-enters the model's
    context on every later turn. `images` are the pictures that go beside it.
    """

    content: str
    images: tuple[AttachedImage, ...] = ()

    def records(self) -> list[dict]:
        """The image records to store, leaving out any that could not be kept."""
        return [image.record() for image in self.images if image.name]


def _is_image(raw: bytes) -> bool:
    """Whether the bytes are in a format `images.prepare` reads."""
    if raw.startswith(_IMAGE_SIGNATURES):
        return True
    # WebP is a RIFF container; the format name sits after the chunk size.
    return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"


def _identify(raw: bytes) -> str | None:
    """The human name of a known binary format, or None if it is not one."""
    for signature, description in _SIGNATURES:
        if raw.startswith(signature):
            if signature == b"PK\x03\x04":
                return _identify_office(raw) or description
            return description
    return None


def _identify_office(raw: bytes) -> str | None:
    """Which Office format a ZIP is, from its members, or None if none or unreadable."""
    try:
        names = set(zipfile.ZipFile(io.BytesIO(raw)).namelist())
    except zipfile.BadZipFile:
        # A user's upload: a truncated archive is named as a ZIP, not a 500.
        return None
    return next((kind for member, kind in _OFFICE_MEMBERS if member in names), None)


def _is_data(text: str) -> bool:
    """
    Whether decoded text is data - JSON, JSON lines or a delimited table - rather
    than something a person wrote to be read.

    Decided by content, never the name (this module's first rule). A table is a
    sample of non-empty lines most of which carry the same non-zero count of one
    delimiter as the first; prose does not keep its commas that regular, and a
    markdown file with a table in it has prose lines around the table. Logs are
    not detected, and are read as documents.
    """
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        for candidate in (stripped, stripped.split("\n", 1)[0]):
            try:
                json.loads(candidate)
            except ValueError:  # boundary: an upload; most text is not JSON
                continue
            return True

    lines = [line for line in text.splitlines()[:DATA_SAMPLE_LINES] if line.strip()]
    if len(lines) < DATA_MIN_LINES:
        return False
    for delimiter in ",\t;|":
        counts = [line.count(delimiter) for line in lines]
        if counts[0] and counts.count(counts[0]) >= DATA_LINE_SHARE * len(lines):
            return True
    return False


def _truncate(text: str, limit: int) -> tuple[str, str]:
    """
    Cut `text` to `limit` characters, returning it and a note fragment.

    Character boundaries, after decoding. The bug this replaces sliced the raw
    *bytes* at a fixed offset and decoded afterwards, so a multi-byte character
    straddling the cut raised UnicodeDecodeError and the entire file was thrown
    away - a 1.5 MB file could be 95% readable and still be discarded whole.
    """
    if len(text) <= limit:
        return text, ""
    return text[:limit], f", truncated from {len(text):,} characters"


def extract(name: str, raw: bytes) -> Attachment:
    """
    Read one file as well as we can, and record what happened.

    PDFs are previewed page by page with pypdf; anything that decodes as UTF-8
    is text; everything else is named as precisely as its magic bytes allow.
    There is no accept/reject decision - an unreadable file still comes back,
    with a note.
    """
    if not raw:
        return Attachment(name=name, text="", note="the file is empty")

    if raw.startswith(PDF_MAGIC):
        try:
            # A page-numbered preview of one batch. Paid OCR belongs to the
            # streaming read_pdf tool, never the upload request (research/0068).
            inline = pdf_pages.preview(raw)
        except Exception:
            # pypdf raises on a truncated, encrypted or malformed file. Letting
            # that propagate would 500 the request before the stream opened,
            # which is the failure 0023 removed everywhere else in this path -
            # and a damaged PDF is exactly the sort of thing a user attaches
            # without knowing.
            logger.exception("Could not read the PDF %s", name)
            return Attachment(
                name=name,
                text="",
                note="could not read: the PDF is damaged, encrypted or not really a PDF",
            )

        if not inline.total:
            return Attachment(name=name, text="", note="the PDF contains no pages")

        text = inline.text.strip()
        if not text:
            if inline.failed:
                # A page that errors is not a scan: the text may be there and
                # unreadable to pypdf, which read_pdf can still render and OCR.
                return Attachment(
                    name=name,
                    text="",
                    note=(
                        f"PDF, {len(raw) / 1000:.0f} KB, but text extraction failed on "
                        f"{inline.failed} of {inline.checked} pages - the file may be "
                        "damaged or use an unsupported encoding"
                    ),
                )
            scope = (
                f"the first {inline.checked} of {inline.total} pages"
                if inline.checked < inline.total
                else "any of its pages"
            )
            return Attachment(
                name=name,
                text="",
                note=(
                    f"PDF, {len(raw) / 1000:.0f} KB, but no text could be extracted from "
                    f"{scope} - it is most likely a scan of a printed document, which has "
                    "no text layer"
                ),
            )
        text, cut = _truncate(text, constants.MAX_ATTACHMENT_CHARS)
        # The preview stops at one batch. Saying so is what stops a model reading
        # a textless first batch as "the whole document is a scan" (research/0068).
        coverage = (
            f" (pages 1-{inline.checked} of {inline.total})"
            if inline.checked < inline.total
            else ""
        )
        return Attachment(
            name=name,
            text=text,
            note=(
                f"extracted {len(text):,} characters from {len(raw) / 1000:.0f} KB of PDF"
                f"{coverage}{cut}"
            ),
        )

    if _is_image(raw):
        try:
            image = images.prepare(raw)
        except Exception:
            # Pillow raises on a truncated file and on a format it has no
            # plugin for. Same reasoning as the PDF above: this runs before the
            # stream opens, so an exception here is a 500 the browser can only
            # call "Request failed", and a damaged image is exactly what a user
            # attaches without knowing.
            logger.exception("Could not decode the image %s", name)
            return Attachment(
                name=name,
                text="",
                note="could not read: this looks like an image but it could not be decoded",
            )
        note = f"{image.source_format} image, {image.source_width}x{image.source_height}"
        return Attachment(name=name, text="", note=note, image=image)

    known = _identify(raw)
    if known == WORD_DOCUMENT:
        # A document someone wrote, read as one since research/0074: its text is
        # inlined like a PDF's rather than left for code to open.
        try:
            text = docx_export.to_text(raw)
        except Exception:
            # Same boundary as the PDF above: a damaged file must not 500 the
            # request before the stream opens. It is still named, and with the
            # code environment on it is still in the workspace to open.
            logger.exception("Could not read the Word document %s", name)
        else:
            text, cut = _truncate(text, constants.MAX_ATTACHMENT_CHARS)
            note = f"Word document, extracted {len(text):,} characters as markdown{cut}"
            return Attachment(name=name, text=text, note=note)
    if known is not None:
        # Named formats are reported by name even though we cannot read them.
        # "could not read: a PNG image" tells the model to say so; "not valid
        # UTF-8" tells it nothing useful.
        return Attachment(
            name=name, text="", note=f"could not read: this is {known}", unread_kind=known
        )

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        kind = f"{len(raw) / 1000:.0f} KB of binary data in no known format"
        return Attachment(name=name, text="", note=f"could not read: {kind}", unread_kind=kind)

    data = _is_data(text)
    text, cut = _truncate(text.strip(), constants.MAX_ATTACHMENT_CHARS)
    kind = "data" if data else "text"
    return Attachment(
        name=name, text=text, note=f"{kind}, {len(text):,} characters{cut}", data=data
    )


def describe_large(name: str, head: bytes, size: int, has_path: bool) -> Attachment:
    """
    What a file too large to preview is, from its first bytes and its size.

    The bytes are never downloaded whole: a 200 MB PDF parsed by pypdf inside the
    chat request is exactly the memory spike direct upload exists to avoid. The
    model gets an honest descriptor and, when there is one, a pointer at the
    workspace copy that `read_pdf`, the photo reader or the code environment can
    open on demand.
    """
    megabytes = size / 1_000_000
    if head.startswith(PDF_MAGIC):
        if has_path:
            note = (
                f"PDF, {megabytes:.0f} MB; too large to preview here - "
                "use read_pdf on the workspace copy to read it page by page"
            )
        else:
            note = (
                f"PDF, {megabytes:.0f} MB; too large to preview here and there is no "
                "workspace copy - enable the code environment or split the file"
            )
        return Attachment(name, "", note)
    if _is_image(head):
        if has_path:
            note = (
                f"image, {megabytes:.0f} MB; too large to attach inline - "
                "the workspace copy can be read with the photo reader"
            )
        else:
            note = f"image, {megabytes:.0f} MB; too large to attach inline"
        return Attachment(name, "", note)
    known = _identify(head)
    if known is not None:
        tail = "open it with the code environment" if has_path else "it is not shown here"
        return Attachment(name, "", f"{known}, {megabytes:.0f} MB; {tail}")
    text = head.decode("utf-8", errors="ignore").strip()
    if text:
        text, _ = _truncate(text, constants.ATTACHMENT_PREVIEW_CHARS)
        tail = (
            "read the rest with the code environment"
            if has_path
            else "the rest is not available here"
        )
        return Attachment(
            name,
            text,
            f"text, {megabytes:.0f} MB; the first {len(text):,} characters are shown - {tail}",
        )
    tail = "open it with the code environment" if has_path else "it is not shown here"
    return Attachment(
        name,
        "",
        f"{megabytes:.0f} MB of binary data in no known format; {tail}",
    )


def _escape(name: str) -> str:
    """Make a filename safe to sit inside an XML-ish attribute."""
    return name.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def _escape_body(text: str) -> str:
    """
    Keep text inside its `<file>` block: a `</file>` of its own would end it early,
    in the timeline and in an edit. The timeline puts it back (cards.js).
    """
    return text.replace("</file>", "&lt;/file>")


def workspace_path(name: str) -> str:
    """Where an uploaded file goes in the workspace, given the name it arrived with."""
    cleaned = _UNSAFE_IN_NAME.sub("_", posixpath.basename(name))
    if cleaned in ("", ".", ".."):
        cleaned = "file"
    return f"{UPLOAD_DIRECTORY}/{cleaned}"


def _stage(workspace_id: str, name: str, raw: bytes) -> tuple[str, str]:
    """
    Put the raw file into the workspace, returning its path and a note fragment.

    A failure here is caught and reported rather than raised, which is the same
    bargain the rest of this module makes: every attachment carries a note,
    including the ones that did not work. Losing the whole message because the
    bucket was briefly unreachable would be much worse than answering from the
    extracted text and saying the original is not available - and the model can
    read that and say so, which is the only thing it could usefully do either
    way.
    """
    if not raw:
        return "", ""

    path = workspace_path(name)
    try:
        workspace_files.upload(workspace_id, path, raw)
    except Exception:
        logger.exception("Could not stage %s into workspace %s", name, workspace_id)
        return "", "; it could not be placed in the workspace"

    return path, f"; the original file is in the workspace at {path}"


def _keep(conversation_id: str, file_name: str, image: images.PreparedImage) -> AttachedImage:
    """
    Put a prepared image into the bucket, returning it with its stored name.

    The same bargain as `_stage`: a failure is a note, not a failed message. The
    bytes are still in hand, so the model sees the picture this turn either way;
    what a failed write costs is every later turn. The name is "" then, and the
    note `render` writes says exactly that so the model can tell the user to
    attach it again if it comes up.
    """
    try:
        name = images.store(conversation_id, image)
    except Exception:
        logger.exception("Could not keep an image from %s for %s", file_name, conversation_id)
        name = ""

    return AttachedImage(
        name=name,
        media_type=image.media_type,
        width=image.width,
        height=image.height,
        data=image.data,
        file_name=file_name,
    )


def _as_upload(entry: UploadedFile | tuple[str, bytes]) -> UploadedFile:
    """Accept the old (name, bytes) form, which is the inline path and tests."""
    if isinstance(entry, UploadedFile):
        return entry
    name, raw = entry
    return UploadedFile.inline(name, raw)


def _read_upload(file: UploadedFile) -> Attachment:
    """Extract what can be extracted, or describe a file too large to download."""
    if file.raw is not None:
        attachment = extract(file.name, file.raw)
    elif file.head:
        attachment = describe_large(file.name, file.head, file.size, bool(file.path))
    else:
        attachment = Attachment(file.name, "", file.note or "the file did not arrive")
        return attachment

    if file.note:
        attachment = Attachment(
            name=attachment.name,
            text=attachment.text,
            note=f"{file.note}; {attachment.note}",
            image=attachment.image,
            unread_kind=attachment.unread_kind,
            data=attachment.data,
        )
    return attachment


def render(
    message: str,
    files: Sequence[UploadedFile | tuple[str, bytes]],
    *,
    conversation_id: str,
    workspace_id: str = "",
    stage_files: bool = False,
    images_visible: bool = False,
    pastes: Sequence[str] = (),
) -> RenderedMessage:
    """
    Build the user's turn: attachments before the question, images alongside.

    Attachments come first and the user's own words last, for two reasons: an
    instruction reads better after the material it refers to, and the bulky part
    of the message stays at a stable position in the prompt, which is where the
    cache wants it.

    Delimiters are XML-ish rather than a Markdown fence because a fence is broken
    by any attachment that contains one - which every Markdown file and most
    code files do.

    `stage_files` is whether the raw files go into the workspace - `workspace_id`,
    the conversation's own or its project's (research/0052) -
    which is on exactly when the code environment is. Where a file is staged, a
    large *data* file is represented by a preview and its path rather than by its
    whole text: that is 0023's rule - the table goes somewhere the model can
    aggregate it, and only the answer enters the context. A *document* is inlined
    whole (up to `MAX_ATTACHMENT_CHARS`) either way, because the rule was written
    for data and applied to documents it made the model sample a witness
    statement by keyword (research/0074, R1). Where a file is not staged, nothing
    changes, because a preview of a file the model has no way to open would be
    strictly worse than the text.

    `images_visible` is whether the model this turn is going to can see images.
    It decides only what the note says. An image is kept and returned either
    way - the conversation may move to a model that can see it - and whether it
    is *sent* is the route's call, from the same flag. The note is the whole
    difference between a model that says "I cannot see the image you attached"
    and one that answers as if it had (research/0038).

    `pastes` are long pastes, which the composer shows as files and which are the
    user's own words: whole, however long, because the same paste typed into the
    box would be (research/0075, D19). The exception is 0074's rule for data the
    code environment can open.
    """
    if not files and not pastes:
        return RenderedMessage(content=message)

    blocks: list[str] = []
    attached: list[AttachedImage] = []
    remaining = constants.MAX_TOTAL_ATTACHMENT_CHARS

    for entry in files:
        file = _as_upload(entry)
        name = file.name
        attachment = _read_upload(file)
        text = attachment.text
        note = attachment.note

        if attachment.image is not None:
            image = attachment.image
            # Kept whether or not this model will be sent it: the record is what
            # lets a later turn on a model that can see images load it back.
            kept = _keep(conversation_id, name, image)
            attached.append(kept)
            # The block gets a body, not just a note. The first live turn showed
            # why: a model that had plainly seen the picture - it named the icons
            # in it - then read the empty body as "nothing could be extracted",
            # which is what an empty body means for every other file, and
            # decided it could not see images after all. The body says which
            # case this is, in the model's own reading position (research/
            # debug/2026-09-13-first-image-turn.md).
            if images_visible:
                note += ", attached"
                if image.resized:
                    note += f" at {image.width}x{image.height}"
                if not kept.name:
                    note += " for this turn only - it could not be kept for later turns"
                text = IMAGE_ATTACHED_BODY
            else:
                note += ", not attached: this model cannot see images"
                text = IMAGE_NOT_ATTACHED_BODY
            # The stored name is the handle the `images` skill edits the picture
            # by (research/0040). It goes in the note whether or not this model
            # can see the image: sending a picture to the image model needs no
            # eyes, only the name.
            if kept.name:
                note += f", stored as {kept.name}"

        path = file.path
        staged = f"; the original file is in the workspace at {path}" if path else ""
        # A direct upload is already in the workspace by the time it gets here.
        # Inline bytes - the local fallback and tests - are staged now.
        if stage_files and not path and file.raw is not None:
            path, staged = _stage(workspace_id or conversation_id, name, file.raw)
        if path and file.raw is not None and file.raw.startswith(PDF_MAGIC):
            note += "; use read_pdf if you need every page or its coverage"
        if path and attachment.unread_kind:
            # Readable after all, by the code environment that now has it.
            note = f"{attachment.unread_kind}, not shown here - open it with the code environment"

        if path and attachment.data and len(text) > constants.MAX_INLINE_ATTACHMENT_CHARS:
            text = text[: constants.ATTACHMENT_PREVIEW_CHARS]
            note += (
                f", of which the first {len(text):,} characters are shown here - "
                "aggregate the rest with the code environment"
            )

        # The total budget is what keeps the stored message inside Firestore's
        # 1 MiB document limit. Spending it in order means an early file is
        # whole rather than every file being uselessly clipped.
        if len(text) > remaining:
            text = text[:remaining]
            note += f", clipped to {remaining:,} characters to fit the message budget"
        remaining -= len(text)

        note += staged
        logger.info("Attachment %s: %s", name, note)
        blocks.append(_block(name, note, text))

    for number, text in enumerate(pastes, start=1):
        note = f"pasted, {len(text):,} characters"
        path = ""
        if stage_files:
            # A name of its own: the next message has a first paste too.
            path, staged = _stage(
                workspace_id or conversation_id,
                f"pasted-text-{uuid4().hex[:8]}.txt",
                text.encode("utf-8"),
            )
            note += staged
        if path and len(text) > constants.MAX_INLINE_ATTACHMENT_CHARS and _is_data(text):
            text = text[: constants.ATTACHMENT_PREVIEW_CHARS]
            note += (
                f", of which the first {len(text):,} characters are shown here - "
                "aggregate the rest with the code environment"
            )
        blocks.append(_block(f"Pasted text {number}", note, text))

    content = "\n".join(blocks) + (f"\n\n{message}" if message else "")
    return RenderedMessage(content=content, images=tuple(attached))


def _block(name: str, note: str, text: str) -> str:
    return f'<file name="{_escape(name)}" note="{_escape(note)}">\n{_escape_body(text)}\n</file>'


# One `<file>` block as `_block` writes it. Mirrors FILE_BLOCK in
# static/js/message.js, which is how the timeline tells a stored turn's
# attachments from the words typed after them.
_FILE_BLOCK = re.compile(r'<file name="[^"]*" note="[^"]*">\n.*?\n</file>', re.DOTALL)


def with_attachments_of(stored: str, message: str) -> str:
    """
    `message`, with the attachments of a stored user turn ahead of it.

    For editing a message (research/0054): the editor holds only the words the
    user typed, and the files they attached come along unchanged. Reusing the
    stored blocks rather than the files means nothing is re-read, re-staged or
    re-kept, and the turn's images keep the names the timeline links them by.
    The blocks are the run `render` writes at the start of the content, joined
    by single newlines and followed by a blank line and the question.
    """
    blocks = []
    position = 0
    while match := _FILE_BLOCK.match(stored, position):
        blocks.append(match.group(0))
        position = match.end() + 1
    if not blocks:
        return message
    return "\n".join(blocks) + (f"\n\n{message}" if message else "")
