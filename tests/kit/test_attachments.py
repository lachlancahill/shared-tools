"""
Reading uploaded files.

Every case here is a way the previous implementation lost a file *silently* -
which is what made "I upload a file and get no response" so hard to see from the
outside. The invariant worth pinning is not that any particular format parses,
but that **nothing is ever dropped without saying so**: every file produces a
block, and every block carries a note.

See research/0023.
"""

import io
import os
import zipfile
from base64 import b64encode

from chat_kit import attachments, constants, images, pdf_pages, uploads

PACKAGE = constants.PACKAGE_DIR


def _pdf(text: str) -> bytes:
    """A real one-page PDF containing `text`, via reportlab (a dev dependency)."""
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawString(100, 700, text)
    pdf.save()
    return buffer.getvalue()


def test_a_file_with_no_extension_is_read_as_text():
    """
    The bug that produced the report: extension matching dropped everything it
    did not recognise, and Makefile, Dockerfile and .gitignore have no extension
    at all. Content decides now.
    """
    result = attachments.extract("Makefile", b"all:\n\techo hi\n")

    assert "echo hi" in result.text
    assert "text" in result.note


def test_pdf_is_read_by_magic_bytes_not_by_name():
    result = attachments.extract("quarterly-report", _pdf("Chop is a Pitbull cross."))

    assert "Chop is a Pitbull" in result.text
    assert "PDF" in result.note


def test_a_pdf_with_no_text_layer_says_it_is_a_scan():
    """
    An empty extraction is not a failure to report as one. The distinction the
    model needs is "retrying will not help", which only the note carries.
    """
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    # A page with no text layer, which is what a scan is to the extractor.
    pdf.showPage()
    pdf.save()

    result = attachments.extract("scan.pdf", buffer.getvalue())

    assert result.text == ""
    assert "scan" in result.note
    assert "any of its pages" in result.note


def test_a_page_that_cannot_be_extracted_is_not_reported_as_a_scan(monkeypatch):
    """
    pypdf can open a PDF and still fail on a page's text. That is not a scan: the
    page may render, so read_pdf can still OCR it (research/0068).
    """
    failed = pdf_pages.PDFPage(1, "", "error", error="RuntimeError")
    monkeypatch.setattr(pdf_pages, "extract_pages", lambda raw: (1, [failed]))

    result = attachments.extract("broken.pdf", _pdf("ignored"))

    assert result.text == ""
    assert "text extraction failed" in result.note
    assert "scan" not in result.note


def test_a_damaged_image_is_a_note_not_a_500():
    """
    Pillow raises on a truncated file, and this runs before the SSE stream
    opens - the same bargain as the damaged PDF below. "looks like an image but
    could not be decoded" is actionable; "not valid UTF-8" is not.
    """
    result = attachments.extract("diagram.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00rest")

    assert result.text == ""
    assert result.image is None
    assert "could not be decoded" in result.note


def _office_file(member: str) -> bytes:
    """The smallest ZIP that has the member an Office format is told apart by."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(member, "<x/>")
    return buffer.getvalue()


def test_office_documents_are_named_by_application():
    for member, kind in (
        ("xl/workbook.xml", "an Excel workbook"),
        ("word/document.xml", "a Word document"),
        ("ppt/presentation.xml", "a PowerPoint presentation"),
    ):
        assert kind in attachments.extract("file", _office_file(member)).note


def test_a_damaged_zip_is_still_named_as_one():
    result = attachments.extract("notes.docx", b"PK\x03\x04\x14\x00\x06\x00padding")

    assert "ZIP-based" in result.note


def test_unknown_binary_is_reported_not_dropped():
    result = attachments.extract("blob.bin", b"\x00\x01\x02\x03\xfe\xff" * 100)

    assert result.text == ""
    assert "binary" in result.note


def test_a_large_utf8_file_is_truncated_not_discarded():
    """
    The old code sliced raw *bytes* at a fixed offset and decoded afterwards, so
    a multi-byte character straddling the cut raised UnicodeDecodeError and the
    whole file was thrown away. Truncating after decoding cannot do that.
    """
    # Three-byte characters, so a byte-offset cut is guaranteed to land
    # mid-codepoint at least two times in three.
    raw = ("…" * (constants.MAX_ATTACHMENT_CHARS + 5_000)).encode("utf-8")

    result = attachments.extract("notes.md", raw)

    assert len(result.text) == constants.MAX_ATTACHMENT_CHARS
    assert "truncated" in result.note


def test_every_file_produces_a_block_even_when_unreadable():
    """
    The property the whole module exists for: a file the user can see attached
    is a file the model is told about, readable or not.
    """
    rendered = attachments.render(
        "what is in these?",
        [("a.txt", b"hello"), ("b.png", b"\x89PNG\r\n\x1a\n\x00"), ("c.bin", b"\xff\xfe\x00\x01")],
        conversation_id="conv-1",
    ).content

    assert rendered.count("<file ") == 3
    assert 'name="a.txt"' in rendered
    assert 'name="b.png"' in rendered
    assert 'name="c.bin"' in rendered
    assert "what is in these?" in rendered


def test_rendering_is_never_empty_when_a_file_was_attached():
    """
    An unreadable file with no typed message used to render to "" and the route
    answered "Message is empty." - the blank-response bug exactly.
    """
    rendered = attachments.render(
        "", [("photo.jpg", b"\xff\xd8\xff\xe0junk")], conversation_id="conv-1"
    ).content

    assert rendered.strip() != ""
    assert "could not be decoded" in rendered


def test_the_question_comes_after_the_attachments():
    """Instruction last: the model should read the material before the ask."""
    rendered = attachments.render(
        "summarise this", [("a.txt", b"hello")], conversation_id="conv-1"
    ).content

    assert rendered.index("<file ") < rendered.index("summarise this")


def test_content_containing_a_markdown_fence_does_not_break_the_delimiter():
    """
    Why the blocks are XML-ish rather than fenced: every Markdown file and most
    code files contain a triple backtick, which closed the old fence early and
    made the rest of the file read as prose.
    """
    rendered = attachments.render(
        "", [("readme.md", b"# Title\n\n```python\nx = 1\n```\n")], conversation_id="conv-1"
    ).content

    assert rendered.count("<file ") == 1
    assert rendered.rstrip().endswith("</file>")


def test_a_quote_in_a_filename_cannot_escape_the_attribute():
    rendered = attachments.render("", [('we"ird.txt', b"hi")], conversation_id="conv-1").content

    assert 'name="we&quot;ird.txt"' in rendered


def test_the_total_budget_is_what_keeps_the_message_inside_firestore():
    """
    Two large attachments used to exceed Firestore's 1 MiB document limit, and
    the write happened before the stream opened - so the user got a 500 and no
    response at all.
    """
    big = ("x" * constants.MAX_ATTACHMENT_CHARS).encode()

    rendered = attachments.render(
        "", [("one.txt", big), ("two.txt", big), ("three.txt", big)], conversation_id="conv-1"
    ).content

    body = sum(len(line) for line in rendered.splitlines())
    assert body < constants.MAX_TOTAL_ATTACHMENT_CHARS + 5_000
    # The third file is still present, just with nothing left to spend on it.
    assert rendered.count("<file ") == 3


def test_the_total_budget_still_clips_documents_inlined_with_code_on(monkeypatch):
    """Documents are inlined whole with code on now, so the total cap is what bounds them."""
    _staged(monkeypatch)
    big = ("A sentence a person wrote. " * 4_000)[: constants.MAX_ATTACHMENT_CHARS].encode()

    rendered = attachments.render(
        "", [("one.txt", big), ("two.txt", big)], conversation_id="conv-1", stage_files=True
    ).content

    body = sum(len(line) for line in rendered.splitlines())
    assert body < constants.MAX_TOTAL_ATTACHMENT_CHARS + 5_000
    assert "clipped to 50,000 characters to fit the message budget" in rendered


def test_too_many_attachments_are_capped():
    payload = [{"name": f"{i}.txt", "data": "aGk="} for i in range(constants.MAX_ATTACHMENTS + 5)]

    assert len(uploads.references(payload)) == constants.MAX_ATTACHMENTS


def test_an_oversized_inline_file_is_reported_rather_than_silently_skipped(monkeypatch):
    """
    Over the local inline cap the bytes are dropped, but the *name* survives, so
    the model still sees a block and can tell the user the file was too large.
    """
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "")
    monkeypatch.setattr(constants, "MAX_INLINE_ATTACHMENT_BYTES", 10)
    oversized = b"a" * 11
    ref = uploads.UploadRef(name="huge.csv", data=b64encode(oversized).decode())

    [file] = uploads.take([ref], user_id="u", workspace_id="w", stage_files=False)

    assert file.raw is None
    assert "over the" in file.note
    assert "huge.csv" in attachments.render("", [file], conversation_id="c").content


def test_data_url_prefixes_are_stripped(monkeypatch):
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "")
    ref = uploads.UploadRef(name="a.txt", data="data:text/plain;base64,aGk=")

    [file] = uploads.take([ref], user_id="u", workspace_id="w", stage_files=False)

    assert file.raw == b"hi"


# --- Staging into the workspace ---
#
# The rule 0023 stated and did not implement for uploads: the file goes somewhere
# the model can act on, and only what it chooses enters the context. Before this,
# the workspace held only what the model wrote, so a model with the code
# environment on would try to reconstruct an attachment from the text it had been
# shown - truncated for a large file and empty for a binary. See research/0026.


def _staged(monkeypatch) -> list[tuple[str, str, bytes]]:
    """Capture what render() puts in the workspace, without touching GCS."""
    calls: list[tuple[str, str, bytes]] = []

    def fake_upload(conversation_id: str, path: str, data: bytes) -> str:
        calls.append((conversation_id, path, data))
        return path

    monkeypatch.setattr(attachments.workspace_files, "upload", fake_upload)
    return calls


def test_the_raw_file_is_staged_and_the_note_says_where(monkeypatch):
    staged = _staged(monkeypatch)

    rendered = attachments.render(
        "summarise", [("notes.md", b"# hi")], conversation_id="conv-1", stage_files=True
    ).content

    assert staged == [("conv-1", "uploads/notes.md", b"# hi")]
    assert "the original file is in the workspace at uploads/notes.md" in rendered


def test_a_file_that_cannot_be_read_is_still_staged(monkeypatch):
    """
    The case the whole change exists for. An .xlsx extracts to nothing, so before
    this the one input the sandbox is best at was the one it could never receive -
    polars and openpyxl are installed and had no bytes to open.
    """
    staged = _staged(monkeypatch)
    workbook = _office_file("xl/workbook.xml")

    rendered = attachments.render(
        "", [("data.xlsx", workbook)], conversation_id="conv-1", stage_files=True
    ).content

    assert staged == [("conv-1", "uploads/data.xlsx", workbook)]
    # Not "could not read": the code environment has it, and the first project
    # test run showed that wording told the user their workbook had not arrived.
    assert "could not read" not in rendered
    assert "an Excel workbook, not shown here - open it with the code environment" in rendered
    assert "uploads/data.xlsx" in rendered


def test_an_unstaged_office_file_still_says_it_could_not_be_read():
    """Without a workspace nothing can open it, so there it is a failure."""
    rendered = attachments.render(
        "", [("data.xlsx", _office_file("xl/workbook.xml"))], conversation_id="conv-1"
    ).content

    assert "could not read: this is an Excel workbook" in rendered


def test_nothing_is_staged_without_a_workspace(monkeypatch):
    """
    With the code environment off there is nothing that could open the file, so
    the message is exactly what it was before this feature existed.
    """
    staged = _staged(monkeypatch)

    rendered = attachments.render(
        "summarise", [("notes.md", b"# hi")], conversation_id="conv-1"
    ).content

    assert staged == []
    assert "workspace" not in rendered


def test_a_failed_upload_becomes_a_note_rather_than_a_failed_message(monkeypatch):
    """
    Losing the whole message because the bucket was briefly unreachable would be
    far worse than answering from the extracted text and saying so.
    """
    monkeypatch.setattr(
        attachments.workspace_files, "upload", lambda *a, **k: (_ for _ in ()).throw(OSError("no"))
    )

    rendered = attachments.render(
        "summarise", [("notes.md", b"# hi")], conversation_id="conv-1", stage_files=True
    ).content

    assert "could not be placed in the workspace" in rendered
    # And the text still got through, which is the whole point of not raising.
    assert "# hi" in rendered


def _csv(characters: int) -> bytes:
    row = "2026-11-20,Wellington,12.5,ok\n"
    return ("date,city,reading,status\n" + row * (characters // len(row))).encode()


def test_a_large_staged_data_file_arrives_as_a_preview_and_a_path(monkeypatch):
    """A table goes where code can aggregate it; only the answer need enter (0023)."""
    _staged(monkeypatch)

    rendered = attachments.render(
        "", [("readings", _csv(60_000))], conversation_id="conv-1", stage_files=True
    ).content

    assert len(rendered) < constants.MAX_INLINE_ATTACHMENT_CHARS
    assert "aggregate the rest with the code environment" in rendered
    assert "uploads/readings" in rendered


def test_a_large_staged_pdf_is_inlined_whole(monkeypatch):
    """
    A document someone wrote is read, not sampled: the preview rule applied to a
    66,000-character casefile is why every turn read it by keyword (research/0074).
    """
    _staged(monkeypatch)
    text = ("The witness said she saw the car at the corner. " * 1_250)[:60_000]
    monkeypatch.setattr(pdf_pages, "preview", lambda raw: pdf_pages.Preview(text, 30, 30, 0))

    rendered = attachments.render(
        "", [("statement.pdf", b"%PDF-1.7 ...")], conversation_id="conv-1", stage_files=True
    ).content

    assert text.strip() in rendered
    assert "shown here" not in rendered
    assert "uploads/statement.pdf" in rendered


def test_a_large_staged_text_document_is_inlined_whole(monkeypatch):
    _staged(monkeypatch)
    prose = (
        "# Chapter one\n\nIt was a long, wet winter, and nobody, least of all the "
        "council, had planned for it.\n\n"
    ) * 600

    rendered = attachments.render(
        "", [("chapter.md", prose.encode())], conversation_id="conv-1", stage_files=True
    ).content

    assert prose.strip() in rendered


def test_json_and_tables_are_data_and_prose_is_not():
    assert attachments._is_data('{"a": [1, 2]}')
    assert attachments._is_data('{"a": 1}\n{"a": 2}\n')  # JSON lines
    assert attachments._is_data(_csv(2_000).decode())
    assert attachments._is_data("a\tb\tc\n" * 10)
    prose = "Dear Sam,\n\nThanks, as ever, for the notes. I read them twice.\n" * 3
    assert not attachments._is_data(prose + "Some lines have commas, some, not.\nNone here\n")
    assert not attachments._is_data("[Page 1]\nThe hearing began at ten.")


def test_a_large_file_with_no_workspace_is_still_inlined_in_full(monkeypatch):
    """
    A preview is only better than the text when something can read the rest. With
    no workspace it would be strictly worse, so the old behaviour stands.
    """
    _staged(monkeypatch)

    rendered = attachments.render("", [("big.csv", _csv(50_000))], conversation_id="conv-1").content

    assert len(rendered) > constants.MAX_INLINE_ATTACHMENT_CHARS


def test_a_small_file_is_still_inlined_whole(monkeypatch):
    """A 5 KB file should not cost a round trip to read - research/0023."""
    _staged(monkeypatch)

    rendered = attachments.render(
        "", [("small.py", b"print(1)\n" * 10)], conversation_id="conv-1", stage_files=True
    ).content

    assert rendered.count("print(1)") == 10
    assert "read the rest" not in rendered


def test_the_user_cannot_choose_where_their_file_lands():
    """
    The filename comes from the user. `workspace_files.object_name` would refuse
    an escape outright, so this is what keeps an awkward name working instead of
    being refused - and keeps it inside uploads/ either way.
    """
    assert attachments.workspace_path("../../etc/passwd") == "uploads/passwd"
    assert attachments.workspace_path("a/b/c.csv") == "uploads/c.csv"
    assert attachments.workspace_path("my report (final).csv") == "uploads/my_report_final_.csv"
    assert attachments.workspace_path("..") == "uploads/file"
    # Extensionless and dotfiles keep the names that make them what they are.
    assert attachments.workspace_path("Makefile") == "uploads/Makefile"
    assert attachments.workspace_path(".gitignore") == "uploads/.gitignore"


def test_a_damaged_pdf_is_a_note_not_a_500():
    """
    pypdf raises on a truncated or encrypted file, and this runs before the SSE
    stream opens - so an unguarded raise is a 500 with no stream, which is the
    failure research/0023 removed everywhere else in this path.
    """
    attachment = attachments.extract("broken.pdf", b"%PDF-1.4\nnot really a pdf")

    assert attachment.text == ""
    assert "could not read" in attachment.note


# --- Images ---
#
# An image is the one attachment that cannot become text. It is decoded, shrunk
# and re-encoded (chat_kit/images.py), sent to a model that can see it as an
# image block, and kept in the bucket so later turns can be sent it again. The
# note says which of those happened, because a model that cannot see images
# has to be able to say so. See research/0038.


def _png(width: int, height: int, mode: str = "RGB") -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new(mode, (width, height), (200, 30, 30) if mode == "RGB" else (200, 30, 30, 128)).save(
        buffer, format="PNG"
    )
    return buffer.getvalue()


def _jpeg(width: int, height: int) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (30, 30, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _kept(monkeypatch) -> list[tuple[str, images.PreparedImage]]:
    """Capture what render() keeps in the bucket, without touching GCS."""
    calls: list[tuple[str, images.PreparedImage]] = []

    def fake_store(conversation_id: str, image: images.PreparedImage) -> str:
        calls.append((conversation_id, image))
        return f"{'0' * 32}.{images.EXTENSIONS[image.media_type]}"

    monkeypatch.setattr(attachments.images, "store", fake_store)
    return calls


def test_an_image_is_decoded_and_measured():
    result = attachments.extract("shot.png", _png(640, 480))

    assert result.text == ""
    assert result.image is not None
    assert result.image.media_type == images.PNG
    assert (result.image.width, result.image.height) == (640, 480)
    assert result.note == "PNG image, 640x480"


def test_a_large_image_is_shrunk_to_the_edge_limit():
    """
    Anthropic downsamples to this edge before looking; sending more buys nothing
    and costs upload, storage and the bucket read on every later turn.
    """
    result = attachments.extract("photo.jpg", _jpeg(4000, 3000))

    image = result.image
    assert image is not None
    assert max(image.width, image.height) == constants.MAX_IMAGE_EDGE
    assert image.resized
    assert (image.source_width, image.source_height) == (4000, 3000)


def test_a_small_image_is_not_blown_up():
    result = attachments.extract("icon.png", _png(64, 64))

    assert (result.image.width, result.image.height) == (64, 64)
    assert not result.image.resized


def test_photographs_become_jpeg_and_screenshots_stay_png():
    """JPEG artefacts on a screenshot of code are what a model reading it does not need."""
    assert attachments.extract("a.jpg", _jpeg(100, 100)).image.media_type == images.JPEG
    assert attachments.extract("a.png", _png(100, 100)).image.media_type == images.PNG


def test_transparency_survives():
    result = attachments.extract("logo.png", _png(100, 100, mode="RGBA"))

    from PIL import Image

    assert result.image.media_type == images.PNG
    assert Image.open(io.BytesIO(result.image.data)).mode == "RGBA"


def test_exif_is_stripped():
    """A phone photo carries its GPS position in EXIF; the model does not need it."""
    from PIL import Image

    source = Image.new("RGB", (100, 100))
    exif = Image.Exif()
    exif[0x010F] = "A phone"  # Make
    buffer = io.BytesIO()
    source.save(buffer, format="JPEG", exif=exif.tobytes())
    assert Image.open(io.BytesIO(buffer.getvalue())).getexif()[0x010F] == "A phone"

    result = attachments.extract("photo.jpg", buffer.getvalue())

    assert not Image.open(io.BytesIO(result.image.data)).getexif()


def test_an_image_the_model_can_see_is_attached_and_kept(monkeypatch):
    kept = _kept(monkeypatch)

    rendered = attachments.render(
        "what is this?",
        [("shot.png", _png(640, 480))],
        conversation_id="conv-1",
        images_visible=True,
    )

    assert len(kept) == 1
    assert kept[0][0] == "conv-1"
    assert len(rendered.images) == 1
    assert rendered.images[0].name.endswith(".png")
    assert rendered.images[0].content().media_type == images.PNG
    assert rendered.records() == [
        {
            "name": rendered.images[0].name,
            "file_name": "shot.png",
            "media_type": images.PNG,
            "width": 640,
            "height": 480,
        }
    ]
    # The stored name is in the note: it is the handle the `images` skill edits
    # the picture by (research/0040).
    assert f'note="PNG image, 640x480, attached, stored as {rendered.images[0].name}"' in (
        rendered.content
    )
    # A body, not an empty block: an empty body means "nothing extracted" for
    # every other file, and the first live turn showed a model reading it that
    # way for a picture it had already looked at.
    assert "[The image itself is attached to this message" in rendered.content
    assert "what is this?" in rendered.content


def test_the_note_says_when_the_image_was_shrunk(monkeypatch):
    _kept(monkeypatch)

    rendered = attachments.render(
        "", [("photo.jpg", _jpeg(4000, 3000))], conversation_id="conv-1", images_visible=True
    )

    assert f"JPEG image, 4000x3000, attached at {constants.MAX_IMAGE_EDGE}x1176" in rendered.content


def test_an_image_a_model_cannot_see_is_kept_and_the_note_says_so(monkeypatch):
    """
    The case the note exists for. The image is still kept - the conversation
    may move to a model that can see it - but this model is told plainly, so it
    says so to the user instead of answering as if it had looked.
    """
    kept = _kept(monkeypatch)

    rendered = attachments.render(
        "what is this?",
        [("shot.png", _png(640, 480))],
        conversation_id="conv-1",
        images_visible=False,
    )

    assert len(kept) == 1
    assert len(rendered.records()) == 1
    assert "not attached: this model cannot see images" in rendered.content
    assert "[This model cannot see images." in rendered.content


def test_an_image_that_could_not_be_kept_is_still_sent_this_once(monkeypatch):
    """
    The bytes are in hand, so this turn sees the picture regardless; what a
    failed write costs is every later turn, and the note says exactly that.
    """

    def failing_store(conversation_id: str, image: images.PreparedImage) -> str:
        raise RuntimeError("bucket unreachable")

    monkeypatch.setattr(attachments.images, "store", failing_store)

    rendered = attachments.render(
        "", [("shot.png", _png(64, 64))], conversation_id="conv-1", images_visible=True
    )

    assert len(rendered.images) == 1
    assert rendered.images[0].data
    assert rendered.records() == []
    assert "for this turn only" in rendered.content


def test_an_image_is_also_staged_into_the_workspace(monkeypatch):
    """With the code environment on, the original bytes go to uploads/ like any file."""
    _kept(monkeypatch)
    staged = _staged(monkeypatch)
    raw = _png(64, 64)

    rendered = attachments.render(
        "", [("shot.png", raw)], conversation_id="conv-1", stage_files=True, images_visible=True
    )

    assert staged == [("conv-1", "uploads/shot.png", raw)]
    assert "uploads/shot.png" in rendered.content


def test_webp_is_read_as_an_image():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), (1, 2, 3)).save(buffer, format="WEBP")

    result = attachments.extract("pic.webp", buffer.getvalue())

    assert result.image is not None
    assert result.note.startswith("WEBP image, 80x60")


def test_a_gif_becomes_its_first_frame_as_png():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("P", (40, 40)).save(buffer, format="GIF")

    result = attachments.extract("anim.gif", buffer.getvalue())

    assert result.image.media_type == images.PNG
    assert result.note.startswith("GIF image, 40x40")


def test_a_photo_through_the_local_inline_path_is_kept_and_shrunk(monkeypatch):
    """A real 6 MB JPEG gets through the inline cap and comes out at model size."""
    from PIL import Image

    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "")
    source = Image.frombytes("RGB", (2400, 1800), os.urandom(2400 * 1800 * 3))
    buffer = io.BytesIO()
    source.save(buffer, format="JPEG", quality=95)
    raw = buffer.getvalue()
    assert len(raw) > 5_000_000

    ref = uploads.UploadRef(name="photo.jpg", data=b64encode(raw).decode())
    [file] = uploads.take([ref], user_id="u", workspace_id="w", stage_files=False)

    assert file.name == "photo.jpg"
    assert file.raw == raw
    assert images.prepare(file.raw).width == constants.MAX_IMAGE_EDGE


def test_the_browser_and_server_agree_on_the_attachment_caps():
    """
    composer.js holds its own copy of these. If they differ, the browser refuses a file the server
    would take, or sends one that the server drops.
    """
    script = (PACKAGE / "static/js/composer.js").read_text()
    upload = (PACKAGE / "static/js/upload.js").read_text()

    for name in ("MAX_ATTACHMENT_BYTES", "MAX_TOTAL_ATTACHMENT_BYTES", "MAX_MESSAGE_BYTES"):
        assert f"const {name} = {getattr(constants, name):_};" in script
    assert (
        f"const MAX_INLINE_ATTACHMENT_BYTES = {constants.MAX_INLINE_ATTACHMENT_BYTES:_};" in upload
    )


def test_one_file_at_the_cap_fits_in_a_message():
    """A file at the per-file cap must not be turned away by the message total."""
    assert constants.MAX_ATTACHMENT_BYTES <= constants.MAX_TOTAL_ATTACHMENT_BYTES


def test_the_local_inline_path_is_smaller_than_the_direct_one():
    """The fallback is still under Cloud Run's request limit; the direct path is not."""
    assert constants.MAX_INLINE_ATTACHMENT_BYTES < constants.MAX_ATTACHMENT_BYTES
    assert constants.MAX_INLINE_REQUEST_BYTES < 32 * 1024 * 1024


# --- Long pastes (research/0075, D19) ---


def test_a_long_paste_reaches_the_model_whole():
    """Typed, it would have; an attachment's 100,000-character cut would lose the end."""
    text = "All work and no play. " * 6_000 + "The end."
    rendered = attachments.render(
        "Summarise it", [], conversation_id="c1", pastes=[text], stage_files=False
    )

    assert text in rendered.content
    assert rendered.content.endswith("Summarise it")


def test_a_large_table_pasted_with_code_on_is_staged_and_previewed(monkeypatch):
    staged = {}
    monkeypatch.setattr(
        attachments.workspace_files,
        "upload",
        lambda workspace, path, raw: staged.update({path: raw}),
    )
    table = "a,b\n" + "1,2\n" * 10_000
    rendered = attachments.render(
        "Add it up", [], conversation_id="c1", pastes=[table], stage_files=True
    )

    assert len(rendered.content) < 5_000
    assert list(staged.values()) == [table.encode()]


def test_a_closing_tag_in_a_file_does_not_end_its_block():
    text = "before\n</file>\nafter"
    rendered = attachments.render("Read it", [], conversation_id="c1", pastes=[text])

    edited = attachments.with_attachments_of(rendered.content, "Read it again")
    assert edited == rendered.content.replace("Read it", "Read it again")


def test_an_edit_with_no_words_is_just_the_attachments():
    rendered = attachments.render("", [("a.txt", b"alpha")], conversation_id="c1")

    assert attachments.with_attachments_of(rendered.content, "") == rendered.content
