"""
What a web tool showed the model, as data for the reader (research/0075, D18).

The app marks each link in an answer with whether the model opened that address,
saw it only in search results, or neither. That rests on these records and never
on the text of a result: a preview holds 2,000 characters of a page, and a real
source past the cut would be marked "not seen".
"""

from chat_kit.tools.context import ToolContext


def record_opened(context: ToolContext, url: str, result: dict) -> bool:
    """
    Record a page the tools service was asked to read. Returns whether it was read.

    The service names the address a page was read from, after redirects, and names
    none when nothing was read: a refusal, a dead host, a page with no text. That
    address is recorded as well as the one asked for, because either may be the
    one the answer links. A service too old to name it is given the benefit of the
    doubt: opened, with whatever status it gave, or none.
    """
    status = result.get("status")
    if (status or 0) >= 400 or result.get("url") == "":
        return False
    for address in dict.fromkeys([url, result.get("url") or url]):
        context.sources.append({"url": address, "title": "", "kind": "open", "status": status})
    return True
