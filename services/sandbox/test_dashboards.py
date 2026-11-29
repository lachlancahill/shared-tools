"""
/edit and /render: the two endpoints research/0060 added for dashboards.

`/edit` is `edit_file`'s backend, and what it must never do is guess: text that
is not there, or is there twice, is refused with a reason the model can act on,
and the file is left as it was. `/render` is `check_dashboard`'s, and the browser
itself cannot run here (see test_browse.py), so what is tested is the contract
around it: the page and its assets are answered from the request, every other
request is refused *and reported*, and a browser failure is a 400 the model
reads.

Run with `uv run --directory services/sandbox pytest`.
"""

import base64

import pytest

import app
import render
import tenancy
import workspace


@pytest.fixture
def resident(tmp_path, monkeypatch):
    """A resident workspace with one file in it, and no landing or push."""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "page.html").write_text("<p>max=10</p>\n<p>max=20</p>\n", encoding="utf-8")
    monkeypatch.setattr(tenancy, "WORKSPACE", root)
    monkeypatch.setattr(app, "_land", lambda refresh: (None, "ws", False, []))
    pushed = []
    monkeypatch.setattr(workspace, "push", lambda client, workspace_id: pushed.append(workspace_id))
    return root, pushed


def edit(old: str, new: str = "x", path: str = "page.html"):
    return app.app.test_client().post(
        "/edit", json={"path": path, "old_string": old, "new_string": new}
    )


def test_an_edit_replaces_the_one_occurrence_and_pushes(resident):
    root, pushed = resident

    response = edit("max=10", "max=15")

    assert response.status_code == 200
    assert (root / "page.html").read_text() == "<p>max=15</p>\n<p>max=20</p>\n"
    assert pushed == ["ws"]


@pytest.mark.parametrize(
    ("old", "reason"),
    [("max=99", "not in the file"), ("<p>", "appears 2 times")],
)
def test_text_missing_or_repeated_is_refused_and_nothing_changes(resident, old, reason):
    root, pushed = resident
    before = (root / "page.html").read_text()

    response = edit(old)

    assert response.status_code == 400
    assert reason in response.get_json()["error"]
    assert (root / "page.html").read_text() == before
    assert pushed == []


def test_an_edit_outside_the_workspace_is_refused(resident):
    response = edit("root", path="../../etc/passwd")
    assert response.status_code == 400


# --- /render ---


class _Request:
    def __init__(self, url):
        self.url = url


class _Route:
    def __init__(self, url):
        self.request = _Request(url)
        self.outcome = None

    def fulfill(self, **kwargs):
        self.outcome = ("fulfilled", kwargs)

    def abort(self):
        self.outcome = ("aborted", None)


class _Page:
    """Plays the page load: the document, its assets, and one request it should not make."""

    requests = (
        "https://dashboard.check/",
        "https://dashboard.check/static/vendor/plotly.min.js?v=1",
        "https://evil.example/collect?d=1",
    )

    def __init__(self):
        self.handlers = {}
        self.routes = []

    def on(self, event, handler):
        self.handlers[event] = handler

    def route(self, pattern, handler):
        self.handler = handler

    def goto(self, url, **kwargs):
        for requested in self.requests:
            route = _Route(requested)
            self.handler(route)
            self.routes.append(route)
        self.handlers["pageerror"](RuntimeError("DATA is not defined"))

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, script):
        return 900

    def screenshot(self, **kwargs):
        return b"png-bytes"


class _Browser:
    def __init__(self, page):
        self.page = page

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def new_page(self, **kwargs):
        return self.page


def test_render_answers_the_page_and_its_assets_and_reports_the_rest(monkeypatch):
    page = _Page()
    monkeypatch.setattr("camoufox.sync_api.Camoufox", lambda **kwargs: _Browser(page))

    result = render.render(
        "https://dashboard.check/",
        "<p>page</p>",
        "sandbox allow-scripts",
        {"/static/vendor/plotly.min.js": "window.Plotly = {}"},
    )

    document, asset, beacon = page.routes
    assert document.outcome[0] == "fulfilled"
    # Served under the same policy the app serves it under, so a request the
    # policy would refuse fails here too.
    assert document.outcome[1]["headers"]["Content-Security-Policy"] == "sandbox allow-scripts"
    assert asset.outcome[0] == "fulfilled"
    assert asset.outcome[1]["body"] == "window.Plotly = {}"
    # text/ or application/javascript, depending on the host's mime tables.
    assert asset.outcome[1]["content_type"].endswith("javascript")
    assert beacon.outcome == ("aborted", None)
    assert any("evil.example" in problem for problem in result["problems"])
    assert any("DATA is not defined" in problem for problem in result["problems"])
    assert base64.b64decode(result["screenshot"]) == b"png-bytes"


def test_a_browser_failure_is_a_message_for_the_model(monkeypatch):
    class _Boom:
        def __enter__(self):
            raise RuntimeError("browser crashed")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("camoufox.sync_api.Camoufox", lambda **kwargs: _Boom())

    response = app.app.test_client().post(
        "/render", json={"url": "https://dashboard.check/", "html": "", "csp": "", "assets": {}}
    )

    assert response.status_code == 400
    assert "could not open the dashboard" in response.get_json()["error"]
