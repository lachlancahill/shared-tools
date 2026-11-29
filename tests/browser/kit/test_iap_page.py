"""
The page of an app behind IAP (shared-tools 0009): signed in by the header alone.

The browser's half of IAP mode: the page draws and starts with no password controls,
and the identity reaches it from IAP's header through the real loader. The page's
API is the faked one the other page tests use.
"""

import threading
from dataclasses import replace
from unittest.mock import patch

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from chat_kit import config
from chat_kit.data.users import User
from tests.browser.kit.conftest import FAKE_STREAM, USER, Backend
from tests.kit.conftest import TEST_CONFIG

EMAIL = "staff@example.com"


@pytest.fixture(scope="module")
def iap_base_url():
    from chat_kit.app import create_app

    app = create_app(replace(TEST_CONFIG, iap_allows=lambda email: email == EMAIL))
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    made = User({**USER, "id": EMAIL, "username": EMAIL})
    with patch.object(User, "from_iap", return_value=made):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


@pytest.fixture
def page(browser, iap_base_url):
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        # What IAP adds to every request it admits.
        extra_http_headers={"X-Goog-Authenticated-User-Email": f"accounts.google.com:{EMAIL}"},
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(FAKE_STREAM)
    page.route("**/api/**", Backend().handle)
    yield page
    context.close()
    assert not errors, errors


def test_the_page_starts_without_password_controls(page, iap_base_url):
    page.goto(iap_base_url + "/")
    page.wait_for_function("() => !document.body.hasAttribute('data-navigating')")
    expect(page.locator("#account-name")).to_have_text(USER["username"])
    page.locator(".kit-nav-account").click()
    menu = page.locator("#kit-nav-menu")
    expect(menu.get_by_role("menuitem", name="Settings")).to_be_visible()
    expect(menu.get_by_role("menuitem", name="Log out")).to_have_count(0)

    page.goto(iap_base_url + "/settings")
    expect(page.get_by_role("heading", name="About you")).to_be_visible()
    expect(page.get_by_role("heading", name="Password")).to_have_count(0)
