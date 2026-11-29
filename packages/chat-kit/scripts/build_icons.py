"""
Build static/icons.svg, the one icon sprite (research/0075, D5).

Lucide icons (ISC licence), fetched at a pinned version and reduced to one
<symbol> each, drawn with the text's own colour. Add a name below and run:

    uv run scripts/build_icons.py
"""

import logging
import re
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

LUCIDE_VERSION = "1.79.0"
SOURCE = "https://unpkg.com/lucide-static@{version}/icons/{name}.svg"
OUTPUT = Path(__file__).parent.parent / "src" / "chat_kit" / "static" / "icons.svg"

ICONS = (
    "arrow-down",
    "arrow-up",
    "book-open",
    "chart-column",
    "check",
    "chevron-down",
    "chevron-left",
    "chevron-right",
    "copy",
    "download",
    "ellipsis",
    "external-link",
    "file-text",
    "folder",
    "folder-plus",
    "globe",
    "image",
    "list",
    "log-out",
    "mail",
    "maximize-2",
    "message-square",
    "mic",
    "minimize-2",
    "monitor",
    "moon",
    "panel-left",
    "panel-right",
    "paperclip",
    "pencil",
    "plus",
    "rotate-cw",
    "scale",
    "search",
    "settings",
    "shield",
    "square",
    "square-pen",
    "sun",
    "table",
    "terminal",
    "thermometer",
    "trash-2",
    "user",
    "x",
)


def symbol(client: httpx.Client, name: str) -> str:
    response = client.get(SOURCE.format(version=LUCIDE_VERSION, name=name))
    response.raise_for_status()
    body = re.search(r"<svg[^>]*>(.*)</svg>", response.text, re.DOTALL).group(1)
    return f'<symbol id="{name}" viewBox="0 0 24 24">{re.sub(r"\s*\n\s*", "", body)}</symbol>'


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with httpx.Client(follow_redirects=True) as client:
        symbols = [symbol(client, name) for name in ICONS]
    OUTPUT.write_text(
        f"<!-- Lucide {LUCIDE_VERSION}, ISC licence: https://lucide.dev/license. "
        "Built by scripts/build_icons.py -->\n"
        '<svg xmlns="http://www.w3.org/2000/svg">\n' + "\n".join(symbols) + "\n</svg>\n"
    )
    logger.info("Wrote %d icons to %s", len(symbols), OUTPUT)


if __name__ == "__main__":
    main()
