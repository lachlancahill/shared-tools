"""
The bar on every page of every app (shared-tools 0017).

What these guard: the tab a page is under is the one marked, on the kit's pages and on a
host's own; tabs that follow grants are asked with the viewer IAP names even where the
kit's door refuses them (the clinic app's dashboards); the chat page still reads no
database for it; and the bar's stylesheet, loaded where the kit's is not, keeps the kit's
colours.
"""

import re
from dataclasses import replace
from unittest.mock import patch

import pytest
from flask import Flask

from chat_kit import config, constants, nav
from chat_kit.app import create_app, init_app
from chat_kit.config import MenuLink, Tab
from chat_kit.data.users import User
from tests.kit.conftest import TEST_CONFIG

FITNESS = replace(
    TEST_CONFIG,
    chat_path="/coach",
    nav=(
        Tab("Today", "/"),
        Tab("Progress", "/progress", also=("/exercises",)),
        Tab("Coach", "/coach"),
    ),
    menu=(
        MenuLink("Feedback", "/backlog", "message-square"),
        MenuLink("Corpus", "/corpus", "book-open", admins_only=True),
    ),
)
HEADER = "X-Goog-Authenticated-User-Email"


@pytest.fixture(autouse=True)
def restore():
    yield
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


def current(html: str) -> list[str]:
    return re.findall(r'<a href="[^"]*" aria-current="page">([^<]*)</a>', html)


def test_the_page_is_under_the_tab_owning_the_longest_part_of_its_path():
    """`/` is only itself; Progress owns its exercise pages, the chat its projects'."""
    config.configure(FITNESS)
    for path, tab in [
        ("/", "Today"),
        ("/progress", "Progress"),
        ("/exercises/7", "Progress"),
        ("/history", None),
        ("/projects/p1", "Coach"),
    ]:
        found = nav.current_tab(FITNESS.nav, path)
        assert (found.label if found else None) == tab, path


def test_tabs_that_follow_grants_are_asked_with_whom_iap_names():
    """The clinic app's dashboards are not the kit's: someone without Ask still has tabs."""
    asked = []

    def workspaces(viewer):
        asked.append(viewer)
        return (Tab("Clinic", "/dashboards/clinic/"),)

    host = Flask(__name__, static_folder=None)
    host.add_url_rule("/dashboards/clinic/", "dash", lambda: host.jinja_env.globals["kit_nav"]())
    clinic = replace(TEST_CONFIG, chat_path="/ask/", iap_allows=lambda email: False, nav=workspaces)
    init_app(host, clinic)
    html = host.test_client().get(
        "/dashboards/clinic/", headers={HEADER: "accounts.google.com:Staff@Example.com"}
    )
    assert asked == ["staff@example.com"]
    assert current(html.get_data(as_text=True)) == ["Clinic"]
    # Refused by the kit's door, so nothing of the chat's is offered.
    assert "Settings" not in html.get_data(as_text=True)


def test_the_menu_shows_admin_links_only_to_the_admin():
    app = create_app(FITNESS)
    app.config.update(TESTING=True)
    client = app.test_client()
    for username, shown in [("admin", True), ("sam", False)]:
        user = User({"id": "u1", "username": username, "password": "x"})
        with (
            patch("chat_kit.data.users.ADMIN_USERNAME", "admin"),
            patch("flask_login.utils._get_user", return_value=user),
        ):
            html = client.get("/settings").get_data(as_text=True)
        assert ('href="/corpus"' in html) is shown
        assert ('href="/admin/"' in html) is shown
        assert 'href="/backlog"' in html
        assert current(html) == []


def test_the_chat_page_draws_the_bar_without_reading_the_database():
    """chat 0076 D3: its bar's admin links wait, hidden, for the page's bootstrap."""
    app = create_app(FITNESS)
    app.config.update(TESTING=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "u1"
    with patch.object(User, "get_by_id", side_effect=AssertionError("read the database")):
        html = client.get("/coach").get_data(as_text=True)
    assert current(html) == ["Coach"]
    assert re.search(r'href="/admin/" data-admin-only hidden', html)
    assert re.search(r'href="/corpus" data-admin-only hidden', html)


def test_a_bar_that_lacks_the_chat_or_names_an_unknown_icon_does_not_start():
    with pytest.raises(ValueError, match="include the chat"):
        config.configure(replace(FITNESS, nav=(Tab("Today", "/"),)))
    with pytest.raises(ValueError, match="icons"):
        config.configure(replace(FITNESS, menu=(MenuLink("Feedback", "/f", "no-such-icon"),)))


def test_the_bars_stylesheet_keeps_the_kits_colours():
    """nav.css stands alone on pages without core.css, so it carries copies of its tokens."""
    static = constants.PACKAGE_DIR / "static"
    tokens = dict(
        re.findall(r"--([a-z-]+): (light-dark\([^)]*\));", (static / "core.css").read_text())
    )
    copies = re.findall(r"--kn-([a-z-]+): (light-dark\([^)]*\));", (static / "nav.css").read_text())
    assert len(copies) >= 10
    for name, value in copies:
        assert tokens[name] == value, name
