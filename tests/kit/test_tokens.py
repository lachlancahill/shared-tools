"""
Text stays legible on every surface, in both themes (research/0075, D4).

The old blue was under AA as text on the tinted surfaces and finished tool rows
fell to 2.46:1, which nobody notices in a diff.
"""

import re
from pathlib import Path

import pytest

from chat_kit import constants

CSS = (Path(constants.PACKAGE_DIR) / "static" / "core.css").read_text()
TOKENS = {
    name: (light, dark)
    for name, light, dark in re.findall(
        r"--([\w-]+): light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\);", CSS
    )
}
SURFACES = ("page", "side", "raised", "hover", "bubble", "code")
INKS = ("ink", "soft", "accent", "danger", "warn", "ok")


def _luminance(colour: str) -> float:
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", [0, 1], ids=["light", "dark"])
@pytest.mark.parametrize("ink", INKS)
def test_text_meets_aa_on_every_surface(ink, theme):
    worst = min(_contrast(TOKENS[ink][theme], TOKENS[s][theme]) for s in SURFACES)

    assert worst >= 4.5, f"--{ink} is {worst:.2f}:1"


@pytest.mark.parametrize("theme", [0, 1], ids=["light", "dark"])
def test_text_on_the_blue_meets_aa(theme):
    assert _contrast(TOKENS["fill-ink"][theme], TOKENS["fill"][theme]) >= 4.5
