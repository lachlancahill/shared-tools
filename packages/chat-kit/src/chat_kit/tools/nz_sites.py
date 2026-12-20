"""
The New Zealand law sites that refuse this app's servers, and where their text is held.

legislation.govt.nz answers `fetch_url` and `browse` with a bot check and HTTP 202, and
NZLII with a 403. A 202 is not a refusal `web_memory` can learn from - a browser may get
past one - so a model tried address after address. A line in the system prompt saying the
NZ law tools exist did not stop it, nor get the person told (0 of 4 turns, shared-tools
debug/2026-12-20-held-rules-read-as-not-held). Asking for one of these addresses is the
moment it matters, and the app can see that moment, so the app says it.
"""

from urllib.parse import urlparse

from chat_kit import tool_groups
from chat_kit.tools.context import ToolContext

REFUSING_DOMAINS = ("legislation.govt.nz", "nzlii.org")


def held_instead(url: str, context: ToolContext) -> str | None:
    """
    What to say instead of asking one of these sites, or None to go ahead: for any other
    address, and where this account cannot have the NZ law tools.
    """
    host = urlparse(url).hostname or ""
    if not any(host == d or host.endswith(f".{d}") for d in REFUSING_DOMAINS):
        return None
    refused = (
        f"{host} refuses this app's servers on every address, so this was not requested. "
        "That is known, and not one to log as feedback."
    )
    if tool_groups.NZ_LAW in context.tool_groups:
        return context.fail(
            f"{refused} Read the text with the `nz-law` skill's `nz_read`: it holds New "
            "Zealand's Acts, rules and regulations, and judgments."
        )
    if tool_groups.NZ_LAW in tool_groups.available(context.username):
        label = tool_groups.DETAILS[tool_groups.NZ_LAW][0]
        return context.fail(
            f"{refused} This app holds New Zealand's legislation and judgments itself, but "
            "those tools are off in this conversation. Do not look for copies or proxies. "
            "Answer from what search shows, say that the wording is not checked against the "
            f'official text, and tell the user that turning on "{label}" in a project\'s '
            "settings lets new chats in that project read and check it."
        )
    return None
