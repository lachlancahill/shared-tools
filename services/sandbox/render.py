"""
`POST /render`: open one dashboard page in a browser and report how it went.

The chat app's `check_dashboard` tool sends the page exactly as it would serve
it - the model's fragment already wrapped, with the Content-Security-Policy it
is served under - plus the three static files it loads. The page is answered
from those and nothing else: every other request it makes is refused and
reported, because a served dashboard would have had it refused too
(`connect-src 'none'`), and the model needs to hear that from the check rather
than from the user (research/0060).

Nothing here touches a workspace or the network. The browser is the one
`browse` uses, launched the same way and closed before the call returns.
"""

import base64
import logging
import mimetypes
from urllib.parse import urlparse

from browse import BROWSER_SETTINGS

logger = logging.getLogger(__name__)

# A laptop-width window: wide enough that a two-column layout shows as two
# columns, which is how most users will first see it.
VIEWPORT = {"width": 1100, "height": 800}

# How long the page may take to load, and how long it then gets to settle -
# Plotly draws after the load event, and a chart's first frame is what the
# screenshot is for.
LOAD_TIMEOUT_MS = 30_000
SETTLE_MS = 1_500

# The tallest screenshot taken. A dashboard runs to a few screens at most, and
# past this the picture would be shrunk below legibility before a model saw it.
MAX_SCREENSHOT_HEIGHT = 3_000

# How many problems are reported. A broken loop can log thousands of the same
# error; the first few are what says what is wrong.
MAX_PROBLEMS = 20

# The console messages that mean something went wrong. `trace` is there because
# Plotly reports a bad trace or attribute through console.trace, not .error.
REPORTED_CONSOLE = {"error", "warning", "trace"}


def render(url: str, html: str, csp: str, assets: dict[str, str]) -> dict:
    """
    Load the page, collect what went wrong, and screenshot it.

    Returns {"problems": [...], "screenshot": base64 PNG}. A browser that fails
    outright is a ValueError, which the service answers as a 400 the model reads.
    """
    # Lazy, as in browse.py: most calls to this service never open a browser.
    from camoufox.sync_api import Camoufox

    problems: list[str] = []

    def note(problem: str) -> None:
        if len(problems) < MAX_PROBLEMS:
            problems.append(problem)

    def answer(route) -> None:
        requested = route.request.url
        if requested == url:
            route.fulfill(
                status=200,
                body=html,
                headers={
                    "Content-Type": "text/html; charset=utf-8",
                    "Content-Security-Policy": csp,
                },
            )
            return
        path = urlparse(requested).path
        if path in assets:
            route.fulfill(
                status=200,
                body=assets[path],
                content_type=mimetypes.guess_type(path)[0] or "text/plain",
            )
            return
        note(f"refused request (a dashboard cannot load anything): {requested[:200]}")
        route.abort()

    try:
        with Camoufox(**BROWSER_SETTINGS) as browser:
            page = browser.new_page(viewport=VIEWPORT)
            page.on(
                "console",
                lambda message: (
                    note(f"console.{message.type}: {message.text[:500]}")
                    if message.type in REPORTED_CONSOLE
                    else None
                ),
            )
            page.on("pageerror", lambda error: note(f"uncaught exception: {str(error)[:500]}"))
            page.route("**/*", answer)
            page.goto(url, wait_until="load", timeout=LOAD_TIMEOUT_MS)
            page.wait_for_timeout(SETTLE_MS)
            height = min(
                page.evaluate("document.documentElement.scrollHeight"), MAX_SCREENSHOT_HEIGHT
            )
            screenshot = page.screenshot(
                type="png",
                full_page=True,
                clip={"x": 0, "y": 0, "width": VIEWPORT["width"], "height": height},
            )
    except Exception as exc:
        logger.warning("render failed: %s", exc.__class__.__name__)
        raise ValueError(
            f"The browser could not open the dashboard ({exc.__class__.__name__}: {exc})."
        ) from exc

    logger.info("render: %d problem(s)", len(problems))
    return {"problems": problems, "screenshot": base64.b64encode(screenshot).decode("ascii")}
