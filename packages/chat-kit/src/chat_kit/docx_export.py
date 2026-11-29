"""
Word documents to and from the markdown an answer is written in (research/0074, R3).

Two directions, both small:

* `to_docx` turns an assistant message's markdown `content` into a `.docx`, for
  the "Word" button on every answer. It exists so a model never has to write a
  speech or a letter inside a Python string to give the user a Word file: the
  draft goes in the reply, where the user can read it, and the app makes the file.
* `to_text` turns a `.docx` back into markdown-ish text, for the file viewer and
  for a Word document attached to a message. It is read as data and shown through
  the same sanitised markdown path as every answer; nothing here is ever served
  as a page (research/0025, 0061).

**Not a general markdown engine.** `to_docx` handles what answers are made of:
headings, paragraphs, bulleted and numbered lists (one level of nesting), bold,
italic, inline code, links (their text), block quotes, fenced code blocks and
pipe tables. It does not handle images, footnotes, HTML, nested quotes, task
lists, lists nested deeper than one level (they are drawn at the second level),
or a table cell's alignment. Those come through as their text.

Numbered lists are written with their own numbers as text rather than Word's
automatic numbering, because python-docx's "List Number" style continues one
count across the whole document: a second list would start at 4.

python-docx (and lxml under it) is imported inside each function: neither is
needed until someone asks for a Word file, and a Cloud Run cold start pays for
every import made at startup.
"""

import io
import re

# Plain, readable defaults: the body font and size, and the space between blocks.
BODY_FONT = "Calibri"
BODY_POINTS = 12
CODE_FONT = "Consolas"
SPACE_AFTER_POINTS = 6
LINE_SPACING = 1.15
# The hanging indent a numbered item is drawn with, in inches per level.
NUMBER_INDENT_INCHES = 0.25

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
# Inline spans, longest markers first so `***` is not read as `**` then `*`.
_INLINE = re.compile(
    r"(\*\*\*(?P<both>.+?)\*\*\*"
    r"|\*\*(?P<bold>.+?)\*\*"
    r"|(?<!\w)__(?P<bold2>.+?)__(?!\w)"
    r"|\*(?P<italic>[^*\s](?:[^*]*?[^*\s])?)\*"
    r"|(?<!\w)_(?P<italic2>[^_\s](?:[^_]*?[^_\s])?)_(?!\w)"
    r"|`(?P<code>[^`]+)`"
    r"|\[(?P<link>[^\]]+)\]\([^)]+\))"
)


def to_docx(markdown: str) -> bytes:
    """The markdown as a Word document's bytes."""
    from docx import Document
    from docx.shared import Pt

    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(BODY_POINTS)
    normal.paragraph_format.space_after = Pt(SPACE_AFTER_POINTS)
    normal.paragraph_format.line_spacing = LINE_SPACING

    lines = markdown.replace("\r\n", "\n").split("\n")
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            _add_inline(document.add_paragraph(), " ".join(paragraph))
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        if _FENCE.match(line):
            flush()
            index = _add_code_block(document, lines, index)
            continue
        if _is_table_start(lines, index):
            flush()
            index = _add_table(document, lines, index)
            continue
        if not line.strip():
            flush()
        elif heading := _HEADING.match(line):
            flush()
            _add_inline(document.add_heading(level=len(heading.group(1))), heading.group(2))
        elif _RULE.match(line):
            flush()
        elif bullet := _BULLET.match(line):
            flush()
            style = "List Bullet 2" if len(bullet.group(1)) >= 2 else "List Bullet"
            _add_inline(document.add_paragraph(style=style), bullet.group(2))
        elif numbered := _NUMBERED.match(line):
            flush()
            _add_numbered(document, numbered.group(2), numbered.group(3), numbered.group(1))
        elif quote := _QUOTE.match(line):
            flush()
            _add_inline(document.add_paragraph(style="Quote"), quote.group(1))
        else:
            paragraph.append(line.strip())
        index += 1
    flush()

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _add_inline(paragraph, text: str) -> None:
    """Add `text` to `paragraph` as runs, bold and italic where the markdown says."""
    position = 0
    for match in _INLINE.finditer(text):
        if match.start() > position:
            paragraph.add_run(text[position : match.start()])
        if match.group("both"):
            run = paragraph.add_run(match.group("both"))
            run.bold = run.italic = True
        elif match.group("bold") or match.group("bold2"):
            paragraph.add_run(match.group("bold") or match.group("bold2")).bold = True
        elif match.group("italic") or match.group("italic2"):
            paragraph.add_run(match.group("italic") or match.group("italic2")).italic = True
        elif match.group("code"):
            paragraph.add_run(match.group("code")).font.name = CODE_FONT
        else:
            paragraph.add_run(match.group("link"))
        position = match.end()
    if position < len(text):
        paragraph.add_run(text[position:])


def _add_numbered(document, number: str, text: str, indent: str) -> None:
    """A numbered item, its number written as text with a hanging indent."""
    from docx.shared import Inches

    level = 2 if len(indent) >= 2 else 1
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.left_indent = Inches(NUMBER_INDENT_INCHES * (level + 1))
    paragraph.paragraph_format.first_line_indent = Inches(-NUMBER_INDENT_INCHES)
    paragraph.add_run(f"{number}.\t")
    _add_inline(paragraph, text)


def _add_code_block(document, lines: list[str], start: int) -> int:
    """A fenced block, one monospace paragraph per line. Returns the next index."""
    fence = _FENCE.match(lines[start]).group(1)
    index = start + 1
    while index < len(lines) and not lines[index].strip().startswith(fence):
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.space_after = 0
        paragraph.add_run(lines[index]).font.name = CODE_FONT
        index += 1
    return index + 1


def _cells(line: str) -> list[str]:
    """The cells of one pipe-table row."""
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_table_start(lines: list[str], index: int) -> bool:
    """A pipe row followed by a separator row (`|---|---|`) starts a table."""
    return (
        "|" in lines[index]
        and index + 1 < len(lines)
        and bool(_TABLE_SEPARATOR.match(lines[index + 1]))
        and "-" in lines[index + 1]
    )


def _add_table(document, lines: list[str], start: int) -> int:
    """A pipe table, its header row bold. Returns the next index."""
    header = _cells(lines[start])
    rows = []
    index = start + 2
    while index < len(lines) and "|" in lines[index] and lines[index].strip():
        rows.append(_cells(lines[index]))
        index += 1

    table = document.add_table(rows=1 + len(rows), cols=len(header))
    table.style = "Table Grid"
    for row_index, cells in enumerate([header, *rows]):
        for column, cell in enumerate(table.rows[row_index].cells):
            paragraph = cell.paragraphs[0]
            _add_inline(paragraph, cells[column] if column < len(cells) else "")
            if row_index == 0:
                for run in paragraph.runs:
                    run.bold = True
    return index


def to_text(raw: bytes) -> str:
    """
    A Word document as markdown-ish text: headings as `#`, list items as `-`,
    quotes as `>`, bold and italic marked, tables as pipe tables, in the order the
    document has them.

    Raises whatever python-docx raises for bytes that are not a Word document;
    the callers are the boundary that decides what to say about that.
    """
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(raw))
    blocks = []
    for element in document.element.body.iterchildren():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            block = _paragraph_text(Paragraph(element, document))
        elif tag == "tbl":
            block = _table_text(Table(element, document))
        else:
            continue
        if not block.strip():
            continue
        # Consecutive list items are one list, not a paragraph each.
        listed = block.startswith("- ")
        if blocks and listed and blocks[-1].rsplit("\n", 1)[-1].startswith("- "):
            blocks[-1] += f"\n{block}"
        else:
            blocks.append(block)
    return "\n\n".join(blocks)


def _paragraph_text(paragraph) -> str:
    """One paragraph as a line of markdown."""
    text = _runs_text(paragraph).strip()
    if not text:
        return ""
    style = paragraph.style.name if paragraph.style is not None else ""
    if style == "Title":
        return f"# {text}"
    if style.startswith("Heading ") and style[8:].isdigit():
        return f"{'#' * min(int(style[8:]), 6)} {text}"
    numbered = paragraph._p.pPr is not None and paragraph._p.pPr.numPr is not None
    if style.startswith("List") or numbered:
        return f"- {text}"
    if style in ("Quote", "Intense Quote"):
        return f"> {text}"
    return text


def _runs_text(paragraph) -> str:
    """A paragraph's runs, with bold and italic stretches marked, merged across runs."""
    spans: list[list] = []
    for run in paragraph.runs:
        marks = (bool(run.bold), bool(run.italic))
        if spans and spans[-1][0] == marks:
            spans[-1][1] += run.text
        else:
            spans.append([marks, run.text])
    parts = []
    for (bold, italic), text in spans:
        marker = ("**" if bold else "") + ("*" if italic else "")
        stripped = text.strip()
        if marker and stripped:
            # Markers hug the words: "** word**" is not bold in markdown.
            lead = text[: len(text) - len(text.lstrip())]
            trail = text[len(text.rstrip()) :]
            parts.append(f"{lead}{marker}{stripped}{marker[::-1]}{trail}")
        else:
            parts.append(text)
    return "".join(parts)


def _table_text(table) -> str:
    """A table as a pipe table, its first row the header."""
    rows = [
        [" ".join(cell.text.split()).replace("|", "\\|") for cell in row.cells]
        for row in table.rows
    ]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = [f"| {' | '.join(rows[0])} |", f"|{'---|' * width}"]
    lines += [f"| {' | '.join(row)} |" for row in rows[1:]]
    return "\n".join(lines)
