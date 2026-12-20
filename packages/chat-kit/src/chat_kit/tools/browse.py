"""
`browse`: render one page in a real browser and return its readable text.

This is fetch_url's companion for the pages it cannot read - content rendered
by JavaScript, and pages that block plain HTTP clients. The rendering happens
on the tools service in a camoufox browser (a Firefox fork with anti-detection);
this module is the app's thin client for it, the same shape as tools/fetch.py
(research/0028).

The model is expected to try fetch_url first and reach for browse only when the
extraction ratio says the page is a shell - there is no automatic escalation,
because a block, consent or login page cannot be told apart from a genuinely
JS-rendered one in code (research/0014).
"""

import logging

from chat_kit.sandbox import SandboxUnavailable, call
from chat_kit.tools.context import ToolContext
from chat_kit.tools.nz_sites import held_instead
from chat_kit.tools.sources import record_opened

logger = logging.getLogger(__name__)

BROWSE_SCHEMA = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "The full URL to render, including the scheme (https://...).",
        }
    },
    "required": ["url"],
}

# A browser launch plus a page render is the slowest tool in the app. This is
# the ceiling the app asks for; the client adds the boot allowance on top for
# the first call of a conversation.
BROWSE_TIMEOUT_SECONDS = 60


def _unavailable(exc: SandboxUnavailable) -> str:
    """
    What the model is told when the browse service cannot be reached at all.

    Same shape as fetch's: the service is not coming back this turn, so the
    model should answer from what it has rather than burn the turn's budget
    retrying.
    """
    logger.warning("Browse service unavailable: %s", exc)
    return (
        f"Error: the browse service is unavailable ({exc}). Do not retry it this "
        "turn - answer with what you have and say that you could not read the page."
    )


def browse(url: str, context: ToolContext) -> str:
    """
    Render a page in a browser and return its text and links, errors included.

    Consults the turn's `WebMemory` first. That matters more here than in
    fetch_url: this is the slowest tool in the app, so a repeat of a page
    already rendered - or of a host that already refused the browser - is the
    most expensive wasted call there is.
    """
    held = held_instead(url, context)
    if held is not None:
        return held

    remembered = context.web.recall("browse", url)
    if remembered is not None:
        return remembered

    try:
        result = call("browse", {"url": url}, timeout=BROWSE_TIMEOUT_SECONDS)
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    text = result.get("result")
    if not text:
        return context.fail("Error: the browse service returned nothing.")
    context.web.record("browse", url, text, result.get("status"))
    return text if record_opened(context, url, result) else context.fail(text)
