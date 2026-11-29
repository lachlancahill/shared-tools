"""
A fitness-shaped app: the chat page not at `/` (shared-tools 0012), because fitness's home
and the clinic app's dashboards keep `/`, and the theme fixed dark (0013).
"""

import threading
from dataclasses import replace
from unittest.mock import patch

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from chat_kit import config
from chat_kit.data.users import User
from tests.browser.kit.conftest import CONVERSATION, FAKE_STREAM, USER, Backend, Chat
from tests.kit.conftest import TEST_CONFIG


@pytest.fixture(scope="module")
def coach_url():
    from chat_kit.app import create_app

    app = create_app(replace(TEST_CONFIG, chat_path="/coach", theme="dark"))
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    with patch("flask_login.utils._get_user", return_value=User(dict(USER))):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


def test_a_new_chat_takes_its_address_under_the_chat_path(browser, coach_url):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(FAKE_STREAM)
    backend = Backend()
    page.route("**/api/**", backend.handle)
    chat = Chat(page, f"{coach_url}/coach", backend)
    page.goto(f"{coach_url}/coach")
    expect(page.locator("#account-name")).to_have_text(USER["username"])
    chat.start("Hello")
    expect(page).to_have_url(f"{coach_url}/coach?c={CONVERSATION}")
    # Dark whatever was chosen before, and nowhere to choose another.
    assert page.evaluate("() => document.documentElement.dataset.theme") == "dark"
    assert page.locator("[data-theme-choice]").count() == 0
    context.close()
    assert not errors, errors
