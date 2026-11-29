"""
What the web tools have already done this turn.

Two facts, one object, because they are the same observation from different
angles: a page already read does not need reading again, and a host that has
already refused us will refuse us again. Both cost a round trip through the
tools service and a slice of the turn's context to rediscover.

This is a per-turn memory, not a cache. It lives on the `ToolContext` and dies
with the turn, so nothing here can serve a stale page to a later question - the
only thing it claims is that the web did not change in the last ninety seconds.

**Refusals are remembered per tool, not per host alone.** That distinction is
the whole design, and it comes from a measurement: in the conversation that
prompted this (research/debug/2026-08-23), eBay answered `fetch_url` with HTTP
418 twice and then rendered 2,181 characters of real results to `browse`. A
memory shared across the two tools would have suppressed the one call that
worked, because "blocks plain HTTP clients" is precisely the case `browse`
exists for. So a refused fetch stops further fetches of that host and leaves the
browser free to try.
"""

import logging
from dataclasses import dataclass, field
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# The statuses that mean "this host is refusing us", as opposed to "this page is
# not here" (404) or "the server is broken" (5xx). Only these are worth
# remembering: they are a policy aimed at who we are, so the next path on the
# same host gets the same answer. 429 is included because retrying a rate limit
# inside one turn is exactly the self-inflicted DoS the search cap exists to
# stop (research/0028).
REFUSAL_STATUSES = frozenset({401, 403, 407, 418, 429, 451})

# What the model is told to do instead, once a host has refused this tool.
# fetch_url has somewhere to go - "blocks plain HTTP clients" is the case browse
# exists for - and browse, having already run a real browser, does not.
NEXT_MOVE = {
    "fetch_url": (
        "Try browse, which renders the page in a real browser and sometimes gets through "
        "where a plain HTTP client cannot, or find the information elsewhere."
    ),
    "browse": "Find the information on another site.",
}


@dataclass
class WebMemory:
    """
    The turn's record of web reads and refusals.

    Mutable, and mutated in place through the frozen `ToolContext` that holds
    it - the same arrangement as that dataclass's other live fields.
    """

    # (tool name, url) -> the note line that call returned.
    reads: dict[tuple[str, str], str] = field(default_factory=dict)
    # (tool name, host) -> the note line that host's refusal returned.
    refusals: dict[tuple[str, str], str] = field(default_factory=dict)

    def recall(self, tool: str, url: str) -> str | None:
        """
        What to tell the model instead of making this call, or None to go ahead.

        The exact-URL check comes first: a page we have actually read is a
        better answer than a guess about its host, and on a host with one
        protected path the read is the one that is right.
        """
        note = self.reads.get((tool, url))
        if note is not None:
            return (
                f"{note}\n\nYou already called {tool} on this exact URL earlier this turn, and "
                "its result is above in this conversation. Read it there rather than fetching "
                "it again."
            )

        host = _host(url)
        note = self.refusals.get((tool, host))
        if note is not None:
            return (
                f"{note}\n\nThat was {host} refusing an earlier {tool} call this turn, so this "
                f"one would be refused too and has not been made. Do not call {tool} on {host} "
                f"again this turn. {NEXT_MOVE[tool]}"
            )
        return None

    def record(self, tool: str, url: str, result: str, status: int | None) -> None:
        """Remember one completed call, so `recall` can answer for the next."""
        note = result.split("\n", 1)[0]
        self.reads[(tool, url)] = note
        if status in REFUSAL_STATUSES:
            host = _host(url)
            logger.info(
                "%s was refused by %s (HTTP %s); not retrying it this turn", tool, host, status
            )
            self.refusals[(tool, host)] = note


def _host(url: str) -> str:
    """
    The host a URL points at, lowercased and without port or credentials.

    The exact host, deliberately, rather than the registrable domain. Collapsing
    `www.reddit.com` and `old.reddit.com` would catch more of the retries this
    exists to stop, but there is no public-suffix list in the standard library,
    and a naive "last two labels" turns one blocked `bbc.co.uk` into a ban on
    every `.co.uk` there is. Remembering less is the safe direction: the cost is
    a wasted call, and the alternative's cost is a site the model was never
    allowed to try.
    """
    return urlparse(url).hostname or url
