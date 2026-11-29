"""
An app's own controls on a new chat (shared-tools 0018): the clinic app's saved questions,
drawn by its page module and started with a question, a skill and a title of its own.
"""

import threading
from dataclasses import replace
from unittest.mock import patch

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from chat_kit import config
from chat_kit.data.users import User
from tests.browser.kit.conftest import FAKE_STREAM, USER, Backend, Chat
from tests.kit.conftest import TEST_CONFIG

# A page module with one control: a button that asks a filled-in question.
MODULE = """
export function newChat(host, { ask }) {
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'pack';
  button.textContent = 'Pack';
  button.onclick = () => ask({ question: 'The pack for Sam', skills: ['images'], title: 'Sam · June' });
  host.append(button);
}
"""


@pytest.fixture(scope="module")
def app_url(tmp_path_factory):
    from chat_kit.app import create_app

    folder = tmp_path_factory.mktemp("page")
    (folder / "page.js").write_text(MODULE)
    app = create_app(replace(TEST_CONFIG, page_folder=folder, page_module="page.js"))
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    with patch("flask_login.utils._get_user", return_value=User(dict(USER))):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
    # create_app installs its config for the whole process; the other tests expect theirs.
    config.configure(TEST_CONFIG)


def test_an_apps_control_starts_the_chat_with_its_skill_and_title(browser, app_url):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(FAKE_STREAM)
    backend = Backend()
    page.route("**/api/**", backend.handle)
    chat = Chat(page, app_url, backend)
    page.goto(app_url)
    expect(page.locator("#account-name")).to_have_text(USER["username"])
    page.locator("#pack").click()
    chat.wait_for_turn()
    payload = chat.payload()
    assert (payload["message"], payload["skills"], payload["title"]) == (
        "The pack for Sam",
        ["images"],
        "Sam · June",
    )
    # Only on a new chat: the controls go with the greeting once it has started.
    chat.push(
        "meta",
        {"conversation_id": "conv-1", "name": "Sam · June", "is_new": True, "message_id": "m1"},
    )
    expect(page.locator("#pack")).to_be_hidden()
    context.close()
    assert not errors, errors
