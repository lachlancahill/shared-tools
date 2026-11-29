# /// script
# requires-python = ">=3.13"
# dependencies = ["fonttools[woff]", "httpx"]
# ///
"""
Build static/fonts/ from Carlito (research/0075, D3).

Regular, bold and italic, each split so the Latin Extended range - which holds
the macron vowels (ā ē ī ō ū) - loads only when one appears on the page.

Carlito is under the OFL with "Carlito" a Reserved Font Name, and a subset is a
modified version, so the result carries another name: "Chat Sans".

    uv run scripts/build_fonts.py
"""

import io
import logging
from pathlib import Path

import httpx
from fontTools.subset import Options, Subsetter, parse_unicodes
from fontTools.ttLib import TTFont

logger = logging.getLogger(__name__)

SOURCE = "https://raw.githubusercontent.com/google/fonts/main/ofl/carlito"
OUTPUT = Path(__file__).parent.parent / "src" / "chat_kit" / "static" / "fonts"
STYLES = ("Regular", "Bold", "Italic")
# The same ranges as the @font-face rules in static/core.css.
RANGES = {
    "latin": "0000-00FF,0131,0152-0153,02BB-02BC,02C6,02DA,02DC,2000-206F,20AC,2122,"
    "2190-2193,2212,2215,2248,2260,2264-2265",
    "ext": "0100-0130,0132-0151,0154-02BA,02BD-02C5,02C7-02CC,02CE-02D7,02DD-02FF,"
    "0300-036F,1E00-1EFF,20A0-20AB,20AD-20C0,2C60-2C7F,A720-A7FF",
}
# The name records a reader sees, which must not say Carlito.
FAMILY_NAMES = {1, 4, 16}
UNIQUE_NAMES = {3, 6}


def build(raw: bytes, style: str, part: str) -> None:
    font = TTFont(io.BytesIO(raw))
    options = Options()
    options.flavor = "woff2"
    options.hinting = False
    options.name_IDs = ["*"]
    options.layout_features = [*Options._layout_features_default, "tnum", "lnum"]
    subsetter = Subsetter(options)
    subsetter.populate(unicodes=parse_unicodes(RANGES[part]))
    subsetter.subset(font)
    for record in font["name"].names:
        if record.nameID in FAMILY_NAMES:
            record.string = record.toUnicode().replace("Carlito", "Chat Sans")
        elif record.nameID in UNIQUE_NAMES:
            record.string = record.toUnicode().replace("Carlito", "ChatSans")
    font.flavor = "woff2"
    path = OUTPUT / f"chat-sans-{style.lower()}-{part}.woff2"
    font.save(path)
    logger.info("Wrote %s (%d bytes)", path.name, path.stat().st_size)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    OUTPUT.mkdir(exist_ok=True)
    with httpx.Client(follow_redirects=True) as client:
        (OUTPUT / "OFL.txt").write_bytes(client.get(f"{SOURCE}/OFL.txt").raise_for_status().content)
        for style in STYLES:
            raw = client.get(f"{SOURCE}/Carlito-{style}.ttf").raise_for_status().content
            for part in RANGES:
                build(raw, style, part)


if __name__ == "__main__":
    main()
