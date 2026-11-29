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
