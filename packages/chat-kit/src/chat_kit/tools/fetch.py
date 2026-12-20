"""
`fetch_url`: fetch one page and return its readable text.

The fetching and extraction now happen on the tools service, where the browser
behind `browse` lives too - this module is the app's thin client for it, the
same shape as tools/code.py. The tool definition stays in the app because it is
part of the cached prompt prefix (research/0028).

The first fetch of a conversation pays the tools-service cold start, which is
why an unreachable service tells the model to stop rather than retry: the
service is not coming back this turn.
"""

import logging

from chat_kit.sandbox import SandboxUnavailable, call
from chat_kit.tools.context import ToolContext
from chat_kit.tools.nz_sites import held_instead
from chat_kit.tools.sources import record_opened

logger = logging.getLogger(__name__)

FETCH_URL_SCHEMA = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "The full URL to fetch, including the scheme (https://...).",
        }
    },
    "required": ["url"],
}

# The budget the tools service is allowed for one page fetch and extraction.
# Its own page timeout is 15s; this is the ceiling the app asks for, and the
# client adds the boot allowance on top for the first call of a conversation.
FETCH_TIMEOUT_SECONDS = 30


def _unavailable(exc: SandboxUnavailable) -> str:
    """
    What the model is told when the fetch service cannot be reached at all.

    Distinguished from a page that failed to fetch, because the right next move
    is different: there is no point retrying the same call, and the model
    should answer from what it has and say the page could not be fetched.
    """
    logger.warning("Fetch service unavailable: %s", exc)
    return (
        f"Error: the fetch service is unavailable ({exc}). Do not retry it this "
        "turn - answer with what you have and say that you could not fetch the page."
    )


def fetch_url(url: str, context: ToolContext) -> str:
    """
    Fetch a page and return its main text, errors included.

    The turn's `WebMemory` is consulted first and written to after, so a page
    already read this turn and a host that has already refused us both come back
    without a round trip through the tools service.
    """
    held = held_instead(url, context)
    if held is not None:
        return held

    remembered = context.web.recall("fetch_url", url)
    if remembered is not None:
        return remembered

    try:
        result = call("fetch", {"url": url}, timeout=FETCH_TIMEOUT_SECONDS)
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    text = result.get("result")
    if not text:
        return context.fail("Error: the fetch service returned nothing.")
    status = result.get("status")
    if status == 403:
        text = (
            f"Error: {url} refused the request (403). Some sites block cloud servers; "
            "try another source."
        )
    # `status` is absent from a tools service older than this change, and
    # `None` then means nothing is remembered as a refusal - the safe direction
    # for a deploy that lands one service before the other.
    context.web.record("fetch_url", url, text, status)
    return text if record_opened(context, url, result) else context.fail(text)
