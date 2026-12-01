"""
`web_search`: search the web through the Brave Search API.

Search used to run through our own SearXNG sidecar (research/0015, 0016), but
every engine it proxies is now blocked or CAPTCHA'd from GCP egress - DuckDuckGo,
the last working one, died 2026-08-21. Brave is the one major search API backed
by an **independent index** rather than a Google/Bing reseller, which is the
privacy property it was chosen for: queries are never funneled to Big Tech.
Tavily, the other candidate, retains query data and may share it with Google
(research/0028).

The key lives in the app, not the tools service, for two reasons that reinforce
each other: web_search is the commonest tool call, so it must not pay a
tools-service cold start, and it carries a credential, which belongs where every
other credential already is (research/0014, 0028).

The empty-results path is logged at WARNING rather than swallowed, exactly as it
was with SearXNG - that log line is the health signal for the whole feature. A
provider that stops serving datacenter IPs shows up there before anywhere else.
"""

import logging

import httpx

from chat_kit import constants
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

WEB_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query, phrased as you would type it into a search engine.",
        }
    },
    "required": ["query"],
}

REQUEST_TIMEOUT_SECONDS = 15.0

# How many results are handed to the model. Beyond roughly this many the
# snippets stop adding information and start adding prompt cost.
MAX_RESULTS = 8


def web_search(query: str, context: ToolContext) -> str:
    """
    Run one search and return the results as readable text.

    Returns titles, URLs and snippets. Reading a page is a separate, explicit
    step (`fetch_url`) rather than something done automatically for every hit,
    because eight fetches per search would be slow and mostly wasted.
    """
    query = query.strip()
    if not query:
        return context.fail("Error: the search query was empty.")

    if not constants.BRAVE_API_KEY:
        return context.fail("Error: no search API key is configured, so search is unavailable.")

    if context.searches_remaining[0] <= 0:
        # A real search budget, not an error - the message tells the model what
        # to do instead, which is the difference between ending the research
        # and starting a retry loop that hammers the provider.
        return context.fail(
            f"You have used this turn's budget of {constants.MAX_SEARCHES_PER_TURN} searches. "
            "Do not call web_search again - answer from what you have, or fetch a specific "
            "page whose URL you already know."
        )
    context.searches_remaining[0] -= 1
    context.charges.append(constants.USD_PER_WEB_SEARCH)

    response = httpx.get(
        constants.BRAVE_SEARCH_URL,
        params={"q": query, "count": MAX_RESULTS},
        headers={"X-Subscription-Token": constants.BRAVE_API_KEY},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

    if response.status_code == 429 or response.status_code >= 500:
        # The monthly free quota or a provider outage. Either way the model
        # should stop searching this turn rather than re-query until the
        # limiter lets go - the self-inflicted DoS the cap above exists to
        # prevent.
        logger.warning("Search API returned HTTP %d for %r", response.status_code, query)
        return context.fail(
            f"Error: the search provider returned HTTP {response.status_code}. Search is "
            "unavailable right now - do not retry it this turn."
        )
    response.raise_for_status()

    results = (response.json().get("web") or {}).get("results") or []
    results = results[:MAX_RESULTS]

    if not results:
        # Expected to be the signal that search has stopped working for us, so
        # it is logged at WARNING rather than swallowed into a friendly message.
        logger.warning("Search returned no results for %r", query)
        return f"No results found for {query!r}."

    logger.info("Search for %r returned %d results", query, len(results))

    # What the model was shown of each, for the marks beside an answer's links.
    context.sources.extend(
        {"url": result["url"], "title": result.get("title") or "", "kind": "search"}
        for result in results
        if result.get("url")
    )

    lines = []
    for result in results:
        title = result.get("title") or "(no title)"
        url = result.get("url") or ""
        snippet = (result.get("description") or "").strip()
        lines.append(f"{title}\n{url}\n{snippet}" if snippet else f"{title}\n{url}")

    return f"Search results for {query!r}:\n\n" + "\n\n".join(lines)
