"""
`POST /browse`: render one page in a real browser and return its readable text.

This is the half of research/0013 and 0014 that was designed and never built
until 0028: a page fetch_url cannot read - one that renders its content with
JavaScript, or that blocks plain HTTP clients - is rendered in a **camoufox**
browser (a Firefox fork with anti-detection) so the model gets the text instead
of a shell.

The browser is used single-shot, inside this one request: launch, navigate,
grab the rendered HTML, extract, close. No session survives the call, and that
is deliberate - a session server cannot work on scale-to-zero (research/0013),
and the model is told sessions do not persist rather than being left to discover
it the hard way. There is deliberately no automatic escalation either: the model
reads the extraction ratio from fetch_url and decides for itself whether to try
browse (research/0014).

The URL is validated the same way fetch validates its own, before the browser
touches it - do not hand a private address to a thing that executes page
JavaScript.
"""

import logging
from urllib.parse import urlparse, urlunparse

from fetch import PageResult, UnsafeURLError, _assert_safe_url

logger = logging.getLogger(__name__)

# How long the browser may spend loading the page, in milliseconds. Generous
# enough for a slow JavaScript app, short enough that the model is not left
# hanging on a dead page; the per-command timeout in app.py is the real ceiling.
NAVIGATION_TIMEOUT_MS = 30_000

# How long to wait for the page's network to settle after the DOM is ready.
# `domcontentloaded` fires before most client-side apps have rendered anything,
# and grabbing the HTML then would be no better than fetch_url. `networkidle`
# is the state that means "the app has finished fetching its data" - but it
# never fires on pages with continuous traffic, so it is best-effort with a
# ceiling rather than a hard wait.
SETTLE_TIMEOUT_MS = 10_000

# The minimum time the page gets to render after the DOM is ready, regardless
# of network state. Client-side apps mount their content in a render pass that
# can lag behind even `networkidle`; without a floor, a fast-loading shell is
# read as empty. Two seconds is what a slow single-user page render needs.
MIN_RENDER_TIME_MS = 2_000

# How the browser is launched, here and for /render (render.py). One copy,
# because the environment is a workaround for Cloud Run and both would need it.
#
# Cloud Run's own isolation does not provide the namespaces and seccomp filters
# Firefox's content sandbox expects, so the content process dies with a
# signal-11 segfault and the page closes before it renders (verified live on
# Cloud Run gen1; the same image runs the browser fine in plain Docker). The
# variables disable the sandbox layers that need them.
BROWSER_SETTINGS = {
    "headless": True,
    "args": ["--no-sandbox"],
    "env": {
        "MOZ_DISABLE_CONTENT_SANDBOX": "1",
        "MOZ_DISABLE_GMP_SANDBOX": "1",
        "MOZ_DISABLE_SOCKET_PROCESS_SANDBOX": "1",
        "MOZ_DISABLE_RDD_SANDBOX": "1",
    },
}

# How much extracted text goes back to the model, matching fetch.
MAX_EXTRACTED_CHARS = 50_000

# How many of the page's own links come back with the text.
#
# This exists because the extractor throws links away and that lost a real
# answer: asked for product listings, the model could read the titles and prices
# off a rendered search page and had no way to get the item URLs - trafilatura
# treats a card's anchor as boilerplate no matter what `include_links` says
# (research/debug/2026-08-23). A rendered page knows its own links; handing them
# over is the difference between describing a listing and linking to it.
MAX_LINKS = 40

# The shortest anchor text worth returning. Navigation and chrome ("Cart",
# "Sign in", "EN/USD") is short; the links a reader actually wants carry a
# title. Without this floor the cap above fills with nav, because nav comes
# first in the DOM - on the AliExpress search page that lost the answer, the
# first fifty anchors are all chrome.
MIN_LINK_TEXT_CHARS = 15


def _extract_html(html: str) -> str:
    """Pull the readable text out of the rendered page, dropping boilerplate."""
    # Lazy for the same cold-start reason as in fetch.py.
    import trafilatura

    return trafilatura.extract(html, include_links=True, include_tables=True) or ""


def _collect_links(page) -> list[tuple[str, str]]:
    """
    The page's own links, as (text, url) pairs, in the order they appear.

    Same host only. A rendered commerce or search page carries hundreds of
    outbound links - ads, trackers, locale switchers - and none of them are what
    was being looked for; the ones on the page's own host are the results.
    """
    anchors = page.evaluate(
        # `a.href` rather than the attribute: the DOM property is already
        # resolved against the page's base URL, so a relative href arrives
        # absolute and no join is needed here.
        "() => Array.from(document.querySelectorAll('a[href]'))"
        ".map(a => [a.innerText.trim(), a.href])"
    )
    host = urlparse(page.url).hostname

    seen: set[str] = set()
    links: list[tuple[str, str]] = []
    for text, href in anchors:
        parsed = urlparse(href)
        if parsed.scheme not in ("http", "https") or parsed.hostname != host:
            continue
        if len(text) < MIN_LINK_TEXT_CHARS or href in seen:
            continue
        seen.add(href)
        links.append((" ".join(text.split()), href))
        if len(links) >= MAX_LINKS:
            break
    return links


def browse(url: str) -> PageResult:
    """
    Render one page in a browser and return its text and links, errors included.

    The note says the page was rendered in a browser, which is the whole point
    of the tool: a page that returned a shell to fetch_url is being read for
    real here, and the model should trust the text more than it would a bare
    fetch of the same URL.

    The status of the main navigation comes back alongside, for the same reason
    fetch's does - it is the one signal that separates "this host is refusing
    us" from "this page is genuinely like that". Reading the server's own status
    code is not the same as guessing from the page's text, which research/0014
    rules out and this still does not do.
    """
    url = urlunparse(urlparse(url.strip()))
    try:
        _assert_safe_url(url)
    except UnsafeURLError as exc:
        return PageResult(f"Error: {exc}", None)

    # Lazy: camoufox pulls in playwright, and this service's cold start is
    # already long. A call that never browses should not pay for it.
    from camoufox.sync_api import Camoufox

    try:
        with Camoufox(**BROWSER_SETTINGS) as browser:
            page = browser.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
            except Exception:
                # A page with continuous traffic never idles; the DOM is already
                # loaded, so what we have is what the app has rendered so far.
                logger.info("browse: page did not settle at %s; reading what is there", url)
            page.wait_for_timeout(MIN_RENDER_TIME_MS)
            html = page.content()
            landed = page.url
            links = _collect_links(page)
            # A redirect chain ending in a same-document navigation can leave
            # `response` None; the page still rendered, so that is not an error,
            # only an unknown status.
            status = response.status if response else None
    except Exception as exc:
        # A blocked page, a dead host or a missing browser all land here, and
        # all read the same to the model: try somewhere else.
        logger.warning("browse failed for %s: %s", url, exc.__class__.__name__)
        return PageResult(
            f"Error: the browser could not render {url!r} ({exc.__class__.__name__}). "
            "Try another source, or say the page could not be read.",
            None,
        )

    text = _extract_html(html).strip()

    note = (
        f"Rendered {url} in a browser (HTTP {status}) - "
        f"extracted {len(text)} characters of text and {len(links)} links."
    )
    logger.info("browse: %s", note)

    if not text and not links:
        return PageResult(
            f"{note}\n\nThe page rendered but yielded no readable text - it may be a login, "
            "consent or error screen, or content that was still loading. Try another source.",
            status,
        )

    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS] + "\n\n[truncated]"

    body = text
    if links:
        listed = "\n".join(f"- {t} -> {u}" for t, u in links)
        body += f"\n\nLinks on this page:\n{listed}"

    # A page can answer with an error status and still render words.
    read = landed if (status or 0) < 400 else ""
    return PageResult(f"{note}\n\n{body}", status, read)
