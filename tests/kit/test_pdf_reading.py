"""Page coverage, durable reuse, bounded parallel inference and partial failure."""

import io
import json
import threading
from types import SimpleNamespace

import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from chat_kit import attachments, constants, pdf_pages, workspace_files
from chat_kit.llm.base import ToolCall
from chat_kit.tools import ToolContext, run_tool


def _pdf(kinds):
    out = io.BytesIO()
    pdf = canvas.Canvas(out, pagesize=(300, 400))
    for number, kind in enumerate(kinds, 1):
        if kind == "text":
            pdf.drawString(10, 350, f"Digital page {number}: " + "readable content " * 6)
        else:
            # Distinct colour lets the fake inference identify a page from its
            # actual rendered bytes, rather than depending on worker scheduling.
            image = Image.new("RGB", (300, 400), (number * 20, 50, 100))
            pdf.drawImage(ImageReader(image), 0, 0, width=300, height=400)
        pdf.showPage()
    pdf.save()
    return out.getvalue()


@pytest.fixture
def workspace(monkeypatch):
    """An in-memory bucket; parsing, rendering, dispatch and concurrency stay real."""
    files = {}

    def get(workspace_id, path):
        workspace_files.object_name(workspace_id, path)
        data = files.get((workspace_id, path))
        if data is None:
            return None
        return SimpleNamespace(size=len(data), download_as_bytes=lambda **kwargs: data)

    def upload(workspace_id, path, data):
        workspace_files.object_name(workspace_id, path)
        files[workspace_id, path] = data
        return path

    def delete(workspace_id, path):
        return files.pop((workspace_id, path), None) is not None

    monkeypatch.setattr(workspace_files, "get", get)
    monkeypatch.setattr(workspace_files, "upload", upload)
    monkeypatch.setattr(workspace_files, "delete", delete)
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "deepinfra", "test-key")
    return files


def _context(enabled=True):
    return ToolContext(
        "u1",
        "sam",
        "c1",
        workspace_id="project-p1",
        skills=["attachments"],
        tool_groups=("photo-ocr",) if enabled else (),
        refresh=[],
    )


def _read(context, **arguments):
    return run_tool(
        ToolCall("1", "read_pdf", {"path": "uploads/report.pdf", **arguments}), context
    ).content


def _saved(workspace, context):
    manifests = [
        (path, json.loads(data))
        for (wid, path), data in workspace.items()
        if wid == context.workspace_id and path.endswith("/manifest.json")
    ]
    path, manifest = manifests[-1]
    return path.removesuffix("/manifest.json"), manifest


def test_inline_preview_labels_pages_and_does_not_hide_scan_holes():
    result = attachments.extract("mixed.pdf", _pdf(["text", "scan", "text"]))
    assert "[Page 1]" in result.text and "[Page 3]" in result.text
    assert "[Page 2]\n[No text extracted" in result.text
    # A page-limit marker is not text extracted from a 51-page scan, and the
    # note must not let the model read a textless first batch as the whole file.
    scanned = attachments.extract("scan.pdf", _pdf(["scan"] * 51))
    assert scanned.text == ""
    assert "the first 50 of 51 pages" in scanned.note


def test_a_page_with_no_text_gets_no_empty_file(workspace):
    """An empty file is not a reading; the manifest still records the gap."""
    context = _context(enabled=False)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["scan"] * 2)
    _read(context)
    root, _ = _saved(workspace, context)
    assert not any(path.startswith(f"{root}/pages/") for _, path in workspace)
    combined = workspace[context.workspace_id, f"{root}/document.md"].decode()
    assert "ocr_not_enabled" in combined


def test_parallel_ocr_keeps_page_identity_and_is_reused_on_later_turns(workspace, monkeypatch):
    from photo_ocr import reader

    context = _context()
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["text"] + ["scan"] * 4)
    barrier = threading.Barrier(4, timeout=10)
    lock = threading.Lock()
    active = 0
    peak = 0
    main = threading.get_ident()
    original_render = pdf_pages.PDFRenderer.render

    def render(self, number):
        assert threading.get_ident() == main
        return original_render(self, number)

    def read_photo(raw, api_key):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        barrier.wait()
        with Image.open(io.BytesIO(raw)) as image:
            number = round(image.getpixel((100, 100))[0] / 20)
        with lock:
            active -= 1
        return reader.Reading(f"OCR page {number}", 0.001, False)

    monkeypatch.setattr(pdf_pages.PDFRenderer, "render", render)
    monkeypatch.setattr(reader, "read_photo", read_photo)
    assert "Incomplete or truncated pages: none" in _read(context)
    root, manifest = _saved(workspace, context)
    assert peak == 4
    assert len(context.charges) == 4 and sum(context.charges) == pytest.approx(0.004)
    assert context.photo_reads_remaining == [16]
    assert context.refresh == [True]  # Even after an earlier sandbox call consumed it.
    assert [p["status"] for p in manifest["pages"]] == ["text"] + ["ocr"] * 4
    combined = workspace[context.workspace_id, f"{root}/document.md"].decode()
    for number in range(2, 6):
        page = manifest["pages"][number - 1]
        assert f"OCR page {number}" in workspace[context.workspace_id, page["text_path"]].decode()
        # The rendered JPEG existed only to be read; keeping it would fill the
        # workspace a large upload needs (research/0069).
        assert page["image_path"] is None
        assert (context.workspace_id, f"{root}/pages/{number:04d}.jpg") not in workspace
    assert combined.index("## Page 2") < combined.index("## Page 5")

    def forbidden(*args, **kwargs):
        raise AssertionError("cached OCR must not be paid for again")

    monkeypatch.setattr(reader, "read_photo", forbidden)
    later = _context(enabled=False)
    assert "Incomplete or truncated pages: none" in _read(later)
    assert not later.charges
    assert _saved(workspace, later)[0] == root


def test_permission_budget_and_failed_pages_remain_explicit_and_resumable(workspace, monkeypatch):
    from photo_ocr import reader

    context = _context(enabled=False)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["scan"] * 4)
    _read(context, end_page=3)
    _, manifest = _saved(workspace, context)
    assert [p["reason"] for p in manifest["pages"]] == ["ocr_not_enabled"] * 3 + ["not_requested"]
    assert not context.charges and context.photo_reads_remaining == [20]

    enabled = _context()
    enabled.photo_reads_remaining[0] = 2

    def read_photo(raw, api_key):
        with Image.open(io.BytesIO(raw)) as image:
            number = round(image.getpixel((100, 100))[0] / 20)
        if number == 1:
            raise RuntimeError("provider refused this page")
        return reader.Reading(f"Read page {number}", 0.002, number == 2)

    monkeypatch.setattr(reader, "read_photo", read_photo)
    _read(enabled, end_page=3)
    root, manifest = _saved(workspace, enabled)
    assert [p["status"] for p in manifest["pages"]] == ["error", "ocr", "needs_ocr", "pending"]
    assert manifest["pages"][1]["truncated"]
    assert manifest["pages"][2]["reason"] == "turn_ocr_budget_exhausted"
    assert enabled.photo_reads_remaining == [0] and enabled.charges == [0.002]

    monkeypatch.setattr(
        reader, "read_photo", lambda *a, **kw: reader.Reading("Recovered page", 0.001, False)
    )
    later = _context()
    _read(later)
    _, manifest = _saved(workspace, later)
    assert [p["status"] for p in manifest["pages"]] == ["ocr"] * 4
    assert len(later.charges) == 3  # The truncated reading is kept, not silently retried.
    assert "truncated" in workspace[context.workspace_id, f"{root}/document.md"].decode()


def test_new_source_gets_new_directory_and_invalid_ranges_never_spend(workspace):
    context = _context(enabled=False)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["text", "scan"])
    _read(context)
    old_root, _ = _saved(workspace, context)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["text", "text"])
    _read(context)
    new_root, _ = _saved(workspace, context)
    assert new_root != old_root
    assert (context.workspace_id, f"{old_root}/document.md") in workspace
    assert "Choose physical pages" in _read(context, start_page=3)
    assert (
        "not a PDF"
        in run_tool(ToolCall("2", "read_pdf", {"path": f"{new_root}/document.md"}), context).content
    )
    result = run_tool(ToolCall("3", "read_pdf", {"path": "../escape.pdf"}), context)
    assert "No workspace PDF" in result.content
    assert not context.charges


def test_a_document_over_the_page_cap_is_refused_before_anything_is_written(workspace):
    context = _context(enabled=False)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["text"] * 1001)
    assert f"at most {constants.MAX_PDF_DOCUMENT_PAGES} pages" in _read(context)
    assert not any(path.endswith("manifest.json") for _, path in workspace)


def test_page_batch_limit_and_deleted_saved_readings_are_not_called_complete(workspace):
    context = _context(enabled=False)
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["text"] * 51)
    assert "Read at most 50" in _read(context, end_page=51)
    assert not any(path.endswith("manifest.json") for _, path in workspace)
    assert "Incomplete or truncated pages: 51" in _read(context)
    root, manifest = _saved(workspace, context)
    assert manifest["pages"][-1]["status"] == "pending"
    del workspace[context.workspace_id, manifest["pages"][0]["text_path"]]
    assert "Incomplete or truncated pages: 1" in _read(context, start_page=51)
    _, manifest = _saved(workspace, context)
    assert manifest["pages"][0]["status"] == "error"
    combined = workspace[context.workspace_id, f"{root}/document.md"].decode()
    assert "saved page text is missing" in combined


def test_render_errors_and_illegible_results_are_not_blank_pages(workspace, monkeypatch):
    from photo_ocr import reader

    context = _context()
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["scan"] * 2)
    original_render = pdf_pages.PDFRenderer.render

    def render(self, number):
        if number == 1:
            raise RuntimeError("broken page")
        return original_render(self, number)

    monkeypatch.setattr(pdf_pages.PDFRenderer, "render", render)
    monkeypatch.setattr(
        reader, "read_photo", lambda *a, **kw: reader.Reading("[illegible]", 0.001, False)
    )
    assert "Incomplete or truncated pages: 1-2" in _read(context)
    _, manifest = _saved(workspace, context)
    assert [p["status"] for p in manifest["pages"]] == ["error", "no_legible_text"]
    assert context.photo_reads_remaining == [19] and context.charges == [0.001]
    later = _context()
    _read(later, start_page=2)
    assert not later.charges  # Do not repeatedly pay for the same illegible page.


def test_storage_failure_still_accounts_for_all_inflight_reads(workspace, monkeypatch):
    from photo_ocr import reader

    context = _context()
    workspace[context.workspace_id, "uploads/report.pdf"] = _pdf(["scan"] * 5)
    monkeypatch.setattr(
        reader, "read_photo", lambda *a, **kw: reader.Reading("Paid text", 0.001, False)
    )
    upload = workspace_files.upload

    def fail_page_text(wid, path, data):
        if data.startswith(b"Machine reading") and path.endswith(".txt"):
            raise RuntimeError("storage failed after inference")
        return upload(wid, path, data)

    monkeypatch.setattr(workspace_files, "upload", fail_page_text)
    assert "storage failed after inference" in _read(context)
    assert context.charges == [0.001] * 4
    assert context.photo_reads_remaining == [16]  # The fifth page was never sent.
    _, manifest = _saved(workspace, context)
    assert [p["status"] for p in manifest["pages"]] == ["error"] * 4 + ["needs_ocr"]
