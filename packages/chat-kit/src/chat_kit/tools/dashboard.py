"""
`check_dashboard`: open a dashboard in a real browser before the user does.

The model writes a page it cannot see run. Without this, the first sign of a
typo in a trace name or a variable used before it is defined is the user looking
at a blank frame - and it is a page the user is meant to *use*, so a broken one
costs more than a wrong sentence. The sandbox already carries a browser for
`browse` (research/0028), so a check is one more endpoint there.

The page is rendered exactly as the app would serve it - `dashboards.render`
with the same policy - and sent whole, with the three static files it loads,
because the sandbox can reach neither this app's session-gated route nor, for a
local run, this app at all. Plotly makes that about 4.6 MB per check, which is
a quarter of a second inside the region and was cheaper than any scheme to
cache it there (research/0060).

What comes back is every console error and uncaught exception, every request
the page tried that a served dashboard would have had refused, and a
screenshot - attached for a model that can see images, the same rule as
`generate_image` (research/0041).

Carried by the `dashboards` skill, so it is never in the tool array.
"""

import base64
import functools
import logging

from chat_kit import constants, dashboards
from chat_kit import images as image_store
from chat_kit.llm.base import ImageContent
from chat_kit.sandbox import SandboxUnavailable, call
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

CHECK_DASHBOARD_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "The dashboard's name: `savings` for dashboards/savings.html.",
        },
    },
    "required": ["name"],
}

# The origin the sandbox's browser pretends to load the page from. Never
# resolved: every request is answered by the sandbox itself or refused.
CHECK_ORIGIN = "https://dashboard.check"

# Launching the browser, loading Plotly and settling the page, with room for a
# cold instance on top (the client adds its boot allowance).
CHECK_TIMEOUT_SECONDS = 90


@functools.cache
def _assets() -> dict[str, str]:
    """The static files a dashboard loads, by the path the page asks for them at."""
    static = constants.PACKAGE_DIR / "static"
    return {
        f"/static/{name}": (static / name).read_text(encoding="utf-8") for name in dashboards.ASSETS
    }


def check_dashboard(name: str, context: ToolContext) -> str:
    """Render a dashboard in a browser and report what went wrong, with a screenshot."""
    path = dashboards.page_path(name)
    try:
        dashboard = dashboards.load(context.workspace_id, name)
    except ValueError:
        return context.fail(
            f"Error: {name!r} is not a dashboard name. Use the file's name without the "
            "folder or `.html` - letters, digits, `-` and `_`."
        )
    if dashboard is None:
        return context.fail(f"Error: there is no {path} in the workspace. Write it first.")

    try:
        result = call(
            "render",
            {
                "url": f"{CHECK_ORIGIN}/",
                "html": dashboards.render(dashboard, lambda filename: f"/static/{filename}"),
                "csp": dashboards.content_security_policy(CHECK_ORIGIN),
                "assets": _assets(),
            },
            timeout=CHECK_TIMEOUT_SECONDS,
        )
    except SandboxUnavailable as exc:
        logger.warning("Could not check dashboard %s: %s", name, exc)
        return context.fail(
            f"Error: the browser that checks dashboards is unavailable ({exc}). You can still "
            "share it; tell the user it has not been checked."
        )
    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    parts = []
    if dashboard.problem:
        parts.append(f"The page shows this notice: {dashboard.problem}")
    problems = result.get("problems") or []
    if problems:
        listed = "\n".join(f"- {problem}" for problem in problems)
        parts.append(f"{path} loaded with {len(problems)} problem(s):\n{listed}")
    else:
        parts.append(f"{path} loaded with no errors in the console.")

    screenshot = result.get("screenshot")
    if screenshot and context.images_visible:
        seen = image_store.prepare(base64.b64decode(screenshot))
        context.returned_images.append(ImageContent(media_type=seen.media_type, data=seen.data))
        parts.append(
            "A screenshot of it as first loaded is attached. Look at it: an empty chart, "
            "overlapping labels or a control with no visible effect will not show up as an error."
        )
    else:
        parts.append(
            "You are not shown a screenshot, so an error-free load is all this establishes."
        )
    return "\n\n".join(parts)
