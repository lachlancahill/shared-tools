"""
The bar at a phone's width (shared-tools 0017 D3): its tabs scroll sideways and open with
the current one in view, and the chat page fits under it with its composer on screen.
"""

import threading
from dataclasses import replace
from unittest.mock import patch

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from chat_kit import config
from chat_kit.config import Tab
from chat_kit.data.users import User
from tests.browser.kit.conftest import FAKE_STREAM, USER, Backend
from tests.kit.conftest import TEST_CONFIG

# Moving-house's tabs: more than a phone's width.
HOUSE = replace(
    TEST_CONFIG,
    chat_path="/assistant/",
    nav=tuple(
        Tab(label, f"/{label.lower()}/")
        for label in ("Overview", "Budget", "Plan", "Assistant", "Inventory", "Feedback")
    ),
)


@pytest.fixture(scope="module")
def house_url():
    from chat_kit.app import create_app

    app = create_app(HOUSE)
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    with patch("flask_login.utils._get_user", return_value=User(dict(USER))):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


def test_on_a_phone_the_tabs_scroll_and_the_chat_fits_under_them(browser, house_url):
    context = browser.new_context(viewport={"width": 390, "height": 760}, has_touch=True)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(FAKE_STREAM)
    page.route("**/api/**", Backend().handle)
    page.goto(f"{house_url}/assistant/")
    expect(page.locator("#account-name")).to_have_text(USER["username"])

    tabs = page.locator(".kit-nav-tabs")
    assert tabs.evaluate("t => t.scrollWidth > t.clientWidth")
    current = page.locator('.kit-nav-tabs [aria-current="page"]')
    expect(current).to_have_text("Assistant")
    expect(current).to_be_in_viewport(ratio=1)
    # Scrolled to the end, the last tab clears the edge's fade (nav.css).
    tabs.evaluate("t => { t.scrollLeft = t.scrollWidth; }")
    last, strip = page.locator(".kit-nav-tabs a").last.bounding_box(), tabs.bounding_box()
    assert last["x"] + last["width"] <= strip["x"] + strip["width"] - 19
    # The page itself never scrolls sideways or down: the chat is a frame under the bar.
    assert page.evaluate("() => document.documentElement.scrollWidth") == 390
    expect(page.locator("#composer")).to_be_in_viewport(ratio=1)

    page.locator(".kit-nav-account").click()
    expect(page.get_by_role("menuitem", name="Settings")).to_be_in_viewport(ratio=1)
    # The admin's link, shown once the page's bootstrap says who this is.
    expect(page.get_by_role("menuitem", name="Admin")).to_be_visible()
    context.close()
    assert not errors, errors


# An app's own page drawn on the server, as the clinic app's dashboards are: two of the
# bar's paths are panels of this one page (0019 D1), and it is drawn in the theme the
# cookie names, stamped on <html> (0019 D2).
HOST_PAGE = """<!doctype html>
<html data-theme="{{ drawn }}"><head>{{ kit_nav_head() }}</head>
<body>{{ kit_nav() }}<main id="shown" data-drawn="{{ drawn }}">{{ shown }}</main>
<script>
  window.loaded = (window.loaded || 0) + 1;
  window.heard = [];
  document.addEventListener('kit-theme', (event) => window.heard.push(event.detail));
  const show = () => { document.getElementById('shown').textContent = location.pathname.split('/')[2]; };
  document.addEventListener('kit-navigate', (event) => {
    const path = new URL(event.detail.href).pathname;
    if (!path.startsWith('/board/')) return;
    event.preventDefault();
    history.pushState({}, '', path);
    show();
  });
  window.addEventListener('popstate', show);
</script></body></html>"""

BOARDS = replace(
    TEST_CONFIG,
    nav=(Tab("Ask", "/"), Tab("One", "/board/one/"), Tab("Two", "/board/two/")),
)


@pytest.fixture(scope="module")
def boards_url():
    from flask import Flask, render_template_string

    from chat_kit import nav
    from chat_kit.app import init_app

    server = Flask(__name__, static_folder=None)
    init_app(server, BOARDS)
    server.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)

    @server.get("/board/<name>/")
    def board(name):
        return render_template_string(HOST_PAGE, shown=name, drawn=nav.chosen_theme() or "light")

    http = make_server("127.0.0.1", 0, server, threaded=True)
    with patch("flask_login.utils._get_user", return_value=User(dict(USER))):
        threading.Thread(target=http.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{http.server_port}"
        http.shutdown()
    config.configure(TEST_CONFIG)


def test_a_page_shows_the_tabs_it_claims_without_a_load(browser, boards_url):
    page = browser.new_page()
    page.goto(f"{boards_url}/board/one/")
    current = page.locator('.kit-nav-tabs [aria-current="page"]')
    expect(current).to_have_text("One")

    page.get_by_role("link", name="Two").click()
    expect(page.locator("#shown")).to_have_text("two")
    expect(current).to_have_text("Two")
    assert page.url == f"{boards_url}/board/two/"
    page.go_back()
    expect(page.locator("#shown")).to_have_text("one")
    expect(current).to_have_text("One")
    assert page.evaluate("() => window.loaded") == 1

    # A tab the page does not draw is a link like any other.
    page.locator(".kit-nav-tabs a", has_text="Ask").click()
    page.wait_for_url(f"{boards_url}/")
    page.close()


@pytest.mark.parametrize(
    ("system", "stored", "showing"),
    [
        # System on a dark phone: the server cannot know, the browser tells it.
        ("dark", None, "dark"),
        # A choice made before the cookie existed (0017): in storage, no cookie behind it.
        ("light", "dark", "dark"),
    ],
)
def test_a_page_drawn_on_the_server_draws_the_theme_showing(browser, boards_url, system, stored, showing):
    context = browser.new_context(color_scheme=system)
    if stored:
        context.add_init_script(f"localStorage.setItem('theme', '{stored}')")
    page = context.new_page()
    page.goto(f"{boards_url}/board/one/")
    # Drawn light, for want of a cookie: the page is told, and the next load is right.
    page.wait_for_function("() => window.heard.length === 1")
    assert page.evaluate("() => window.heard") == [showing]
    page.reload()
    expect(page.locator("#shown")).to_have_attribute("data-drawn", showing)
    assert page.evaluate("() => document.documentElement.dataset.theme") == showing
    page.wait_for_timeout(200)
    assert page.evaluate("() => window.heard") == []

    # A choice in the menu redraws the page in it.
    page.locator(".kit-nav-account").click()
    other = "light" if showing == "dark" else "dark"
    page.get_by_role("button", name=other.title()).click()
    assert page.evaluate("() => window.heard") == [other]
    context.close()
