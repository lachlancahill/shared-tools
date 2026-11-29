"""
Dashboards: an interactive page the model writes, served inside a sandbox.

A dashboard is `dashboards/<name>.html` in a workspace, plus an optional
`dashboards/<name>.json` holding its data. The model writes **only the part that
is specific to the request** - the controls, the charts, the arithmetic between
them - and this module wraps it into a page that brings the rest: the app's
stylesheet for dashboards, Plotly, the data as `window.DATA`, and a small runtime
that themes the charts and sizes the frame (static/dashboard/). That split is
the point of the design. A self-contained HTML file spends most of its length on
a `<head>`, a few hundred lines of CSS and data pasted in as literals; here the
model writes about what a Dash app would be, and still has all of HTML and
JavaScript when the request needs something nobody planned for (research/0060).

**The data is a separate file, written by code.** The model reads the user's
spreadsheets in the sandbox and writes the JSON from Python, so the figures never
pass through its context - the same argument as `share_file` taking a path
rather than content (research/0025) - and re-running that script refreshes the
dashboard without touching the page.

**Served inline, which every other workspace file never is.** A workspace file
is a forced download because model-written HTML on the origin that holds the
session cookie is stored XSS (research/0025). This is the second exception after
`/images/` (research/0038), and it holds for a different reason: not that the
bytes are ours - they are entirely the model's - but that the response carries a
`sandbox` Content-Security-Policy. The page gets an opaque origin, even opened
in a tab of its own, so it cannot read the cookie, call the API as the user or
touch storage; and `connect-src 'none'` stops it sending what it shows anywhere,
which matters when an instruction hidden in a fetched page could write one.
"""

import html
import json
import logging
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass

from chat_kit import constants, workspace_files

logger = logging.getLogger(__name__)

# One word: it is a filename and a URL segment, and nothing needs more.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_PAGE_PATH = re.compile(rf"^{constants.DASHBOARD_FOLDER}/([A-Za-z0-9][A-Za-z0-9_-]{{0,63}})\.html$")

# What every dashboard page loads, as paths under static/. Plotly is pinned at
# 2.35.2 on purpose: 3.0 removed the `title: 'text'` shorthand that models write
# by habit, and a title that silently vanishes is the worst kind of failure.
STYLESHEET = "dashboard/dashboard.css"
PLOTLY = "vendor/plotly.min.js"
RUNTIME = "dashboard/dashboard.js"
ASSETS = (STYLESHEET, PLOTLY, RUNTIME)

# The page around the model's fragment. The empty icon stops the browser asking
# for /favicon.ico, which the policy refuses - noise that `check_dashboard` would
# otherwise report as a problem for the model to chase. The runtime comes after
# the stylesheet so the theme it reads off the CSS is already there, and after
# Plotly so it can wrap it; the fragment's own scripts run after all three. A
# full document the model wrote anyway still works inside <body> - the parser
# drops the extra <html>, <head> and <body> tags and keeps what is in them.
_PAGE = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="{stylesheet}">
<script src="{plotly}"></script>
<script id="dashboard-data" type="application/json">{data}</script>
<script src="{runtime}"></script>
</head>
<body>
{problem}{fragment}
</body>
</html>
"""


@dataclass(frozen=True)
class Dashboard:
    """
    One dashboard as read from the workspace.

    `problem` is a sentence for whoever looks at it - the user on the page, the
    model in `check_dashboard` - when the data could not be used, or "" when it
    could. A problem is shown rather than raised: the page still renders, and
    says what is wrong with it, which is more use than a blank frame.
    """

    name: str
    html: str
    data: object = None
    problem: str = ""


def page_path(name: str) -> str:
    return f"{constants.DASHBOARD_FOLDER}/{name}.html"


def data_path(name: str) -> str:
    return f"{constants.DASHBOARD_FOLDER}/{name}.json"


def name_of(path: str) -> str | None:
    """The dashboard a workspace path is, or None for any other file."""
    match = _PAGE_PATH.match(posixpath.normpath(path.lstrip("/")))
    return match.group(1) if match else None


def title(name: str) -> str:
    """`savings-scenarios` as a reader would name it: "Savings scenarios"."""
    # Only the first letter is raised: `capitalize` would lower the rest, and
    # turn "NZ-super" into "Nz super".
    words = re.sub(r"[-_]+", " ", name).strip()
    return words[:1].upper() + words[1:]


def load(workspace_id: str, name: str) -> Dashboard | None:
    """
    Read one dashboard and its data out of a workspace, or None if it is not there.

    Raises ValueError for a name that is not one word. Callers answer that the
    same way as a missing dashboard, as the download route does (research/0025).
    """
    if not NAME.match(name):
        raise ValueError(f"Not a dashboard name: {name!r}")
    page = workspace_files.get(workspace_id, page_path(name))
    if page is None:
        return None
    source = workspace_files.get(workspace_id, data_path(name))

    size = (page.size or 0) + ((source.size or 0) if source is not None else 0)
    if size > constants.MAX_DASHBOARD_BYTES:
        return Dashboard(
            name=name,
            html="",
            problem=(
                f"This dashboard and its data are {size / 1e6:.1f} MB, over the "
                f"{constants.MAX_DASHBOARD_BYTES / 1e6:.0f} MB a dashboard may be."
            ),
        )

    text = page.download_as_bytes().decode("utf-8", errors="replace")
    if source is None:
        return Dashboard(name=name, html=text)
    try:
        # NaN and Infinity become null. Python's json writes them by default and
        # polars and numpy hand them over freely, but they are not JSON, and the
        # browser's parser would reject the whole file over one of them.
        data = json.loads(source.download_as_bytes(), parse_constant=lambda _: None)
    except ValueError as exc:
        return Dashboard(
            name=name,
            html=text,
            problem=f"{data_path(name)} is not valid JSON ({exc}), so DATA is null.",
        )
    return Dashboard(name=name, html=text, data=data)


def render(dashboard: Dashboard, static_url: Callable[[str], str]) -> str:
    """
    The whole page: the model's fragment inside the app's document.

    `static_url` turns a path under static/ into the URL the page loads it from -
    `url_for` when the app serves it, a fixed path when the sandbox renders it
    for `check_dashboard`.

    The data is re-serialised rather than copied, with every `<` escaped, so no
    string in it can close the <script> it sits in. That is correctness, not
    security: the fragment beside it is arbitrary script already, and the
    sandbox is what contains both.
    """
    data = json.dumps(dashboard.data, ensure_ascii=False, separators=(",", ":"))
    problem = (
        f'<p class="dashboard-problem">{html.escape(dashboard.problem)}</p>\n'
        if dashboard.problem
        else ""
    )
    return _PAGE.format(
        title=html.escape(title(dashboard.name)),
        stylesheet=static_url(STYLESHEET),
        plotly=static_url(PLOTLY),
        runtime=static_url(RUNTIME),
        data=data.replace("<", "\\u003c"),
        problem=problem,
        fragment=dashboard.html,
    )


def content_security_policy(origin: str) -> str:
    """
    The policy a dashboard is served under - the whole of its containment.

    `sandbox` gives the document an opaque origin wherever it is opened, which is
    what makes model-written script safe to run beside the session cookie: it
    cannot read the cookie, send a request as the user, or use storage.
    `allow-downloads` is there for Plotly's own "save as PNG" button, which
    would otherwise sit on every chart and do nothing.

    `connect-src 'none'` and the absence of any outside host mean the page can
    fetch nothing and beacon nothing: what it shows came with it. It does not
    stop the page navigating its own frame to a URL with data in it - no CSP
    directive does, and a second domain would not either. research/0060 records
    that as accepted.

    `origin` is named rather than written `'self'`, because what `'self'` means
    inside an opaque origin is exactly the question a browser could answer
    differently. The scripts are inline and the model's own, so `unsafe-inline`
    and `unsafe-eval` cost nothing the sandbox has not already conceded.
    """
    return "; ".join(
        [
            "sandbox allow-scripts allow-downloads",
            "default-src 'none'",
            f"script-src {origin} 'unsafe-inline' 'unsafe-eval'",
            f"style-src {origin} 'unsafe-inline'",
            "img-src data: blob:",
            "font-src data:",
            "connect-src 'none'",
            "form-action 'none'",
            "base-uri 'none'",
            f"frame-ancestors {origin}",
        ]
    )
