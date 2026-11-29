"""Page-numbered PDF text extraction, shared by previews and the workspace reader."""

import io
import logging
import threading
from dataclasses import dataclass

from chat_kit import constants

logger = logging.getLogger(__name__)

# PDFium is process-global, not merely unsafe within one document. Two HTTP
# requests may read different PDFs simultaneously; protect native calls as well.
_PDFIUM_LOCK = threading.Lock()


@dataclass(frozen=True)
class PDFPage:
    """A physical, one-based page, including pages whose text could not be read."""

    number: int
    text: str
    status: str
    truncated: bool = False
    error: str = ""


def extract_pages(
    raw: bytes, start_page: int = 1, end_page: int | None = None
) -> tuple[int, list[PDFPage]]:
    """Return (total pages, selected pages), bounded to one batch, without cloud OCR."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    total = len(reader.pages)
    end = min(start_page + constants.MAX_PDF_PAGES_PER_READ - 1, total)
    if end_page is not None:
        end = end_page
    if total == 0:
        return 0, []
    if not 1 <= start_page <= end <= total:
        raise ValueError(f"Choose physical pages between 1 and {total}.")
    if end - start_page + 1 > constants.MAX_PDF_PAGES_PER_READ:
        raise ValueError(f"Read at most {constants.MAX_PDF_PAGES_PER_READ} pages per call.")

    pages = []
    for number in range(start_page, end + 1):
        try:
            text = (reader.pages[number - 1].extract_text() or "").strip()
        except Exception as error:
            # Untrusted PDF parsing: one broken page must not hide the others.
            logger.exception("Could not extract PDF page %d", number)
            pages.append(PDFPage(number, "", "error", error=type(error).__name__))
            continue
        truncated = len(text) > constants.MAX_PDF_PAGE_CHARS
        status = (
            "text" if len("".join(text.split())) >= constants.MIN_PDF_TEXT_CHARS else "needs_ocr"
        )
        pages.append(PDFPage(number, text[: constants.MAX_PDF_PAGE_CHARS], status, truncated))
    return total, pages


@dataclass(frozen=True)
class Preview:
    """An upload preview: its inline text, and how much of the document it covers."""

    text: str
    total: int
    checked: int
    failed: int


def preview(raw: bytes) -> Preview:
    """
    Inline text with page boundaries and explicit holes.

    The counts travel beside the text so the caller's note can say how much of the
    document it covers, and can tell a page with no text layer from a page whose
    text could not be extracted. A textless first batch is not proof that the
    whole document is a scan (research/0068).
    """
    total, pages = extract_pages(raw)
    failed = sum(page.status == "error" for page in pages)
    if not any(page.text for page in pages):
        return Preview("", total, len(pages), failed)
    parts = []
    for page in pages:
        body = page.text or f"[No text extracted: {page.status}; this page has not been OCR'd.]"
        if page.truncated:
            body += "\n[Page text truncated.]"
        parts.append(f"[Page {page.number}]\n{body}")
    if total > len(pages):
        parts.append(f"[read {len(pages)} of {total} pages]")
    return Preview("\n\n".join(parts), total, len(pages), failed)


class PDFRenderer:
    """A serial PDFium renderer; never share this object with inference workers."""

    def __init__(self, raw: bytes):
        import pypdfium2

        with _PDFIUM_LOCK:
            self.document = pypdfium2.PdfDocument(raw)

    def close(self):
        with _PDFIUM_LOCK:
            self.document.close()

    def render(self, number: int) -> bytes:
        """Render one physical page as a bounded JPEG, closing native allocations."""
        with _PDFIUM_LOCK:
            return self._render(number)

    def _render(self, number: int) -> bytes:
        page = self.document[number - 1]
        try:
            width, height = page.get_size()
            scale = constants.PDF_RENDER_EDGE / max(width, height)
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil().convert("RGB")
                try:
                    out = io.BytesIO()
                    image.save(out, "JPEG", quality=85)
                    return out.getvalue()
                finally:
                    image.close()
            finally:
                bitmap.close()
        finally:
            page.close()
