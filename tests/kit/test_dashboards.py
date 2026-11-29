"""
Dashboards: a model-written page served inline, inside a sandbox.

The policy header is the whole of what makes this safe - without it, model-written
script runs on the origin that holds the session cookie, which is exactly what
research/0025 exists to prevent. So the tests that matter most are that every
response carries it, with an opaque origin and no network. The rest pin the
contract the `dashboards` skill describes to the model: one flat folder, data in
a sibling JSON file arriving as `DATA`, a share that shows rather than downloads,
and a check that reports what the browser saw.

See research/0060.
"""

import base64
import io
import json
from unittest.mock import patch

import pytest
from PIL import Image

from chat_kit import dashboards, skills
from chat_kit.data import projects
from chat_kit.data.conversations import Conversation, _app_record
from chat_kit.data.users import User
from chat_kit.tools import ToolContext
from chat_kit.tools import dashboard as dashboard_tool
from chat_kit.tools.share import share_file

CONVERSATION = Conversation(
    id="conv-1", user_id="u1", name="c", system_prompt="", temperature=0.0, model_id="m"
)
PROJECT = projects.Project(id="p1", user_id="u1", name="Savings")


class FakeBlob:
    def __init__(self, data: bytes):
        self._data = data
        self.size = len(data)

    def download_as_bytes(self):
        return self._data


def workspace(files: dict[str, bytes]):
    """Patch the workspace to hold exactly these files."""
    blobs = {path: FakeBlob(data) for path, data in files.items()}
    return patch(
        "chat_kit.dashboards.workspace_files.get",
        side_effect=lambda workspace_id, path: blobs.get(path),
    )


def context(**kwargs) -> ToolContext:
    return ToolContext(user_id="u1", username="lachlan", conversation_id="conv-1", **kwargs)


def user() -> User:
    return User({"id": "u1", "username": "lachlan", "password": "x", "usage_cap": 0.0})


# --- Which files are dashboards ---


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("dashboards/savings.html", "savings"),
        ("/dashboards/savings-2050.html", "savings-2050"),
        ("./dashboards/a_b.html", "a_b"),
        ("dashboards/nested/savings.html", None),
        ("outputs/savings.html", None),
        ("dashboards/savings.json", None),
        ("dashboards/.html", None),
        ("dashboards/../dashboards/x.html", "x"),
    ],
)
def test_only_a_page_in_the_one_folder_is_a_dashboard(path, name):
    assert dashboards.name_of(path) == name


@pytest.mark.parametrize("name", ["../secret", "a/b", "", "-x", "a.html", "x" * 65])
def test_a_name_that_is_not_one_word_is_refused_before_storage(name):
    with patch("chat_kit.dashboards.workspace_files.get") as get, pytest.raises(ValueError):
        dashboards.load("conv-1", name)
    assert not get.called


def test_the_title_keeps_capitals_it_was_given():
    assert dashboards.title("NZ-super_plan") == "NZ super plan"


# --- Reading one ---


def test_a_missing_dashboard_is_none():
    with workspace({}):
        assert dashboards.load("conv-1", "savings") is None


def test_the_data_file_becomes_data():
    with workspace(
        {
            "dashboards/savings.html": b"<p>hi</p>",
            "dashboards/savings.json": b'{"wealth": [1, 2]}',
        }
    ):
        dashboard = dashboards.load("conv-1", "savings")

    assert dashboard.data == {"wealth": [1, 2]}
    assert dashboard.problem == ""


def test_nan_from_python_becomes_null_rather_than_breaking_the_page():
    """
    `json.dump` writes NaN by default and numpy hands them over freely; the
    browser's parser rejects the whole file over one.
    """
    with workspace(
        {
            "dashboards/s.html": b"",
            "dashboards/s.json": json.dumps([1.0, float("nan"), float("inf")]).encode(),
        }
    ):
        dashboard = dashboards.load("conv-1", "s")

    assert dashboard.data == [1.0, None, None]


def test_bad_json_is_shown_on_the_page_not_raised():
    with workspace({"dashboards/s.html": b"<p>x</p>", "dashboards/s.json": b"{nope"}):
        dashboard = dashboards.load("conv-1", "s")

    assert dashboard.data is None
    assert "not valid JSON" in dashboard.problem
    assert dashboard.html == "<p>x</p>"


def test_an_oversized_dashboard_says_so_rather_than_loading(monkeypatch):
    monkeypatch.setattr(dashboards.constants, "MAX_DASHBOARD_BYTES", 10)
    with workspace({"dashboards/s.html": b"x" * 6, "dashboards/s.json": b"[1,2,3]"}):
        dashboard = dashboards.load("conv-1", "s")

    assert dashboard.html == ""
    assert "over the" in dashboard.problem


# --- The page around it ---


def test_the_page_brings_the_assets_the_data_and_the_fragment():
    page = dashboards.render(
        dashboards.Dashboard(name="savings", html='<div id="w"></div>', data={"a": 1}),
        lambda filename: f"/static/{filename}",
    )

    assert '<link rel="stylesheet" href="/static/dashboard/dashboard.css">' in page
    assert '<script src="/static/vendor/plotly.min.js"></script>' in page
    assert '<script src="/static/dashboard/dashboard.js"></script>' in page
    assert '{"a":1}' in page
    assert '<div id="w"></div>' in page
    # Stylesheet, then Plotly, then the runtime that themes it, then the page.
    assert page.index("dashboard.css") < page.index("plotly") < page.index("dashboard.js")
    assert page.index("dashboard.js") < page.index('<div id="w">')


def test_no_string_in_the_data_can_close_its_script_block():
    page = dashboards.render(
        dashboards.Dashboard(name="s", html="", data={"x": "</script><script>alert(1)"}),
        lambda filename: filename,
    )

    data_block = page.split('id="dashboard-data" type="application/json">')[1].split("</script>")[0]
    assert "<" not in data_block
    assert json.loads(data_block) == {"x": "</script><script>alert(1)"}


def test_a_problem_is_escaped_onto_the_page():
    page = dashboards.render(
        dashboards.Dashboard(name="s", html="", problem="bad <b>json</b>"),
        lambda filename: filename,
    )
    assert "bad &lt;b&gt;json&lt;/b&gt;" in page


def test_every_asset_the_page_loads_exists():
    """A renamed or deleted asset would load as a 404 inside every dashboard."""
    for name in dashboards.ASSETS:
        assert (dashboards.constants.PACKAGE_DIR / "static" / name).is_file(), name


# --- The routes ---


def open_conversation_dashboard(app, files, conversation=CONVERSATION, name="savings"):
    with (
        patch("flask_login.utils._get_user", return_value=user()),
        patch(
            "chat_kit.routes.dashboards.conversations.get_conversation", return_value=conversation
        ),
        workspace(files),
    ):
        return app.test_client().get(f"/dashboards/c/conv-1/{name}")


def test_a_dashboard_is_served_sandboxed_with_no_network(app):
    """
    The one that matters. The page is entirely model-written script, served from
    the origin that holds the session cookie; this header is what keeps it from
    acting as the user or sending what it shows anywhere.
    """
    response = open_conversation_dashboard(app, {"dashboards/savings.html": b"<p>hi</p>"})

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    policy = response.headers["Content-Security-Policy"]
    directives = [d.strip() for d in policy.split(";")]
    assert "sandbox allow-scripts allow-downloads" in directives
    assert "allow-same-origin" not in policy
    assert "connect-src 'none'" in directives
    assert "default-src 'none'" in directives
    assert "form-action 'none'" in directives
    assert response.headers["Cache-Control"] == "private, no-store"
    assert b"<p>hi</p>" in response.data


def test_the_app_wide_policy_does_not_replace_the_dashboards(app):
    """app.py sets its own policy with setdefault; this route's has to survive it."""
    response = open_conversation_dashboard(app, {"dashboards/savings.html": b""})
    assert response.headers["Content-Security-Policy"].startswith("sandbox ")


def test_another_users_conversation_is_a_404(app):
    response = open_conversation_dashboard(app, {"dashboards/savings.html": b""}, None)
    assert response.status_code == 404


@pytest.mark.parametrize("name", ["missing", "..", "a.b"])
def test_a_missing_or_refused_name_is_a_404(app, name):
    response = open_conversation_dashboard(app, {"dashboards/savings.html": b""}, name=name)
    assert response.status_code == 404


def test_an_anonymous_request_never_reaches_the_dashboard(client):
    response = client.get("/dashboards/c/conv-1/savings")
    assert response.status_code in (302, 401)


def test_a_project_dashboard_is_read_from_the_projects_workspace(app):
    with (
        patch("flask_login.utils._get_user", return_value=user()),
        patch("chat_kit.routes.dashboards.projects.get_project", return_value=PROJECT),
        patch("chat_kit.dashboards.workspace_files.get", return_value=None) as get,
    ):
        response = app.test_client().get("/dashboards/p/p1/savings")

    assert response.status_code == 404
    assert get.call_args.args[0] == "project-p1"


def test_another_users_project_is_a_404(app):
    with (
        patch("flask_login.utils._get_user", return_value=user()),
        patch("chat_kit.routes.dashboards.projects.get_project", return_value=None),
        patch("chat_kit.dashboards.workspace_files.get") as get,
    ):
        response = app.test_client().get("/dashboards/p/p1/savings")

    assert response.status_code == 404
    assert not get.called


# --- Sharing ---


def test_sharing_a_dashboard_shows_it_rather_than_offering_a_download():
    ctx = context()
    with patch("chat_kit.tools.share.workspace_files.get", return_value=FakeBlob(b"<p>")):
        result = share_file("/dashboards/savings.html", ctx, description="What if returns fall")

    assert ctx.shared == [
        {
            "type": "dashboard",
            "name": "savings",
            "path": "dashboards/savings.html",
            "description": "What if returns fall",
        }
    ]
    assert "shown live" in result


def test_any_other_page_is_still_a_download_and_says_how_to_show_one():
    ctx = context()
    with patch("chat_kit.tools.share.workspace_files.get", return_value=FakeBlob(b"<p>")):
        result = share_file("outputs/report.html", ctx)

    assert ctx.shared[0]["type"] == "file"
    assert "dashboards" in result


def test_a_shared_dashboard_is_recorded_in_the_history():
    """
    research/0059's mechanism: without it, the next turn sees a reply describing
    sliders with nothing to say a page was built, or where.
    """
    record = _app_record([{"type": "dashboard", "name": "s", "path": "dashboards/s.html"}])
    assert record == [
        "[The app's record, not part of the reply: share_file showed the dashboard "
        "`dashboards/s.html`]"
    ]


# --- Checking ---


def png() -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def check(result: dict, files=None, **kwargs):
    ctx = context(**kwargs)
    with (
        workspace(files if files is not None else {"dashboards/savings.html": b"<p>"}),
        patch.object(dashboard_tool, "call", return_value=result) as call,
    ):
        text = dashboard_tool.check_dashboard("savings", ctx)
    return text, ctx, call


def test_the_check_sends_the_page_as_served_with_its_assets():
    _, _, call = check({"problems": [], "screenshot": ""})

    payload = call.call_args.args[1]
    assert payload["url"] == "https://dashboard.check/"
    assert "<p>" in payload["html"]
    assert payload["csp"].startswith("sandbox allow-scripts")
    assert set(payload["assets"]) == {f"/static/{name}" for name in dashboards.ASSETS}
    # It touches no workspace, so it carries no workspace token.
    assert call.call_args.kwargs.get("workspace_id") is None


def test_problems_are_listed_for_the_model():
    text, _, _ = check({"problems": ["uncaught exception: DATA is null"], "screenshot": ""})
    assert "1 problem(s)" in text
    assert "DATA is null" in text


def test_a_model_that_can_see_gets_the_screenshot():
    text, ctx, _ = check({"problems": [], "screenshot": png()}, images_visible=True)
    assert len(ctx.returned_images) == 1
    assert "screenshot" in text and "attached" in text


def test_a_model_that_cannot_see_is_told_what_the_check_establishes():
    text, ctx, _ = check({"problems": [], "screenshot": png()}, images_visible=False)
    assert ctx.returned_images == []
    assert "not shown a screenshot" in text


def test_checking_a_dashboard_that_is_not_there_says_to_write_it():
    text, _, call = check({}, files={})
    assert text.startswith("Error:")
    assert not call.called


# --- The skill ---


def test_the_skill_carries_the_check_and_says_what_the_page_provides():
    skill = skills.SKILLS_BY_NAME["dashboards"]
    assert skill.tools == ("check_dashboard",)
    for promise in ("window.DATA", "Plotly", "check_dashboard", "share_file", "edit_file"):
        assert promise in skill.prose


def test_every_class_the_skill_names_is_styled():
    """The skill is the model's only documentation of the stylesheet."""
    css = (dashboards.constants.PACKAGE_DIR / "static" / dashboards.STYLESHEET).read_text()
    for name in ("controls", "stats", "stat", "chart", "grid", "note"):
        assert f"`{name}`" in skills.SKILLS_BY_NAME["dashboards"].prose
        assert f".{name}" in css
