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
from tests.browser.kit.conftest import CONVERSATION, FAKE_STREAM, USER, Backend, Chat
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


@pytest.fixture
def house_url():
    from flask import render_template_string, session

    from chat_kit.app import create_app

    app = create_app(HOUSE)
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)

    @app.before_request
    def sign_in():
        session.setdefault("_user_id", USER["id"])

    @app.get("/plan/")
    def plan():
        return render_template_string(
            "<!doctype html><head>{{ kit_nav_head() }}</head><body>{{ kit_nav() }}Plan</body>"
        )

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
<section id="filters">
  <input type="text" name="title">
  <input type="checkbox" name="filter" checked>
  <input type="radio" name="side" value="a" checked>
  <input type="radio" name="side" value="b">
  <select name="period"><option>Today</option><option>Month</option></select>
  <textarea name="draft"></textarea>
  <input type="password" name="secret">
  <input type="file" name="upload">
  <input type="hidden" name="token" value="fresh-token">
  <div data-kit-forget><input type="text" name="confirmation"></div>
  <select name="disposition" hx-post="/never"><option>Keep</option><option>Sell</option></select>
  <form hx-post="/never" hx-trigger="change"><select name="pace"><option>Easy</option><option>Fast</option></select></form>
  <form hx-post="/never"><textarea name="note"></textarea></form>
  <details><summary>More</summary>Open me</details>
</section>
<div id="scroller" style="height: 60px; overflow: auto"><div style="height: 200px">Scroll</div></div>
<div style="height: 1400px"></div>
<script>
  window.loaded = (window.loaded || 0) + 1;
  window.heard = [];
  document.addEventListener('kit-theme', (event) => window.heard.push(event.detail));
  const show = () => { document.getElementById('shown').textContent = location.pathname.split('/')[2]; };
  document.addEventListener('kit-navigate', (event) => {
    const target = new URL(event.detail.href);
    if (!location.pathname.startsWith('/board/') || !target.pathname.startsWith('/board/')) return;
    event.preventDefault();
    history.pushState({}, '', target);
    show();
  });
  window.addEventListener('popstate', show);
</script></body></html>"""

BOARDS = replace(
    TEST_CONFIG,
    nav=(
        Tab("Ask", "/"),
        Tab("One", "/board/one/"),
        Tab("Two", "/board/two/"),
        Tab("Outside", "/outside/"),
    ),
)


@pytest.fixture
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

    @server.get("/outside/")
    def outside():
        return board("outside")

    http = make_server("127.0.0.1", 0, server, threaded=True)
    with patch("flask_login.utils._get_user", return_value=User(dict(USER))):
        threading.Thread(target=http.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{http.server_port}"
        http.shutdown()
    config.configure(TEST_CONFIG)


def test_a_page_shows_the_tabs_it_claims_without_a_load(browser, boards_url):
    page = browser.new_page()
    page.route("**/api/**", Backend().handle)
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


def test_an_in_place_tab_records_its_final_address(browser, boards_url):
    page = browser.new_page()
    page.goto(f"{boards_url}/board/one/")
    page.get_by_role("link", name="Two").click()
    page.evaluate("() => history.replaceState(null, '', '?view=chosen#focus')")
    page.get_by_role("link", name="Outside").click()
    expect(page.locator("#shown")).to_have_text("outside")
    two = page.get_by_role("link", name="Two")
    expect(two).to_have_attribute("href", "/board/two/?view=chosen#focus")
    two.click()
    expect(page).to_have_url(f"{boards_url}/board/two/?view=chosen#focus")
    # The marked tab is still the way back to its root.
    expect(two).to_have_attribute("href", "/board/two/")
    page.close()


def test_a_fresh_host_page_restores_native_state_by_address(browser, boards_url):
    context = browser.new_context()
    page = context.new_page()
    path = f"{boards_url}/board/one/?view=1"
    page.goto(path)
    title = page.locator('[name="title"]')
    draft = page.locator('[name="draft"]')
    title.fill("Unsent change")
    draft.fill("Keep this after closing")
    page.locator('[name="filter"]').uncheck()
    page.locator('[value="b"]').check()
    page.locator('[name="period"]').select_option("Month")
    page.locator('[name="secret"]').fill("do-not-save")
    page.locator('[name="upload"]').set_input_files(
        {"name": "example.txt", "mimeType": "text/plain", "buffer": b"here"}
    )
    page.locator('[name="token"]').evaluate("(input) => input.value = 'old-token'")
    page.locator('[name="confirmation"]').fill("do-not-restore")
    # Controls that save themselves on change are the server's (0021 D2); a form
    # that writes only on submit keeps its draft.
    page.locator('[name="disposition"]').select_option("Sell")
    page.locator('[name="pace"]').select_option("Fast")
    page.locator('[name="note"]').fill("Unsent note")
    page.locator("summary", has_text="More").click()
    page.locator("#scroller").evaluate("(node) => node.scrollTop = 90")
    page.evaluate("() => scrollTo(0, 430)")
    page.wait_for_function("() => scrollY === 430")
    # A pointer click would first scroll the link into view.
    page.get_by_role("link", name="Outside").evaluate("(link) => link.click()")
    expect(page).to_have_url(f"{boards_url}/outside/")
    expect(title).to_have_value("")
    expect(draft).to_have_value("")
    page.goto(path)
    expect(title).to_have_value("Unsent change")
    expect(draft).to_have_value("Keep this after closing")
    expect(page.locator('[name="filter"]')).not_to_be_checked()
    expect(page.locator('[value="b"]')).to_be_checked()
    expect(page.locator('[name="period"]')).to_have_value("Month")
    expect(page.locator('[name="secret"]')).to_have_value("")
    expect(page.locator('[name="upload"]')).to_have_value("")
    expect(page.locator('[name="token"]')).to_have_value("fresh-token")
    expect(page.locator('[name="confirmation"]')).to_have_value("")
    expect(page.locator('[name="disposition"]')).to_have_value("Keep")
    expect(page.locator('[name="pace"]')).to_have_value("Easy")
    expect(page.locator('[name="note"]')).to_have_value("Unsent note")
    expect(page.locator("#filters details")).to_have_js_property("open", True)
    expect(page.locator("#scroller")).to_have_js_property("scrollTop", 90)
    page.wait_for_function("() => scrollY === 430")

    saved = context.storage_state()
    context.close()
    context = browser.new_context(storage_state=saved)
    page = context.new_page()
    page.goto(path)
    expect(page.locator('[name="draft"]')).to_have_value("Keep this after closing")
    expect(page.locator('[name="title"]')).to_have_value("")
    expect(page.locator("#filters details")).to_have_js_property("open", False)
    context.close()


def test_assistant_returns_to_the_chat_and_its_draft_and_model(browser, house_url):
    context = browser.new_context()
    page = context.new_page()
    page.add_init_script(FAKE_STREAM)
    backend = Backend()
    backend.conversation()
    page.route("**/api/**", backend.handle)
    chat = Chat(page, house_url, backend)
    root = f"{house_url}/assistant/"
    saved_chat = f"{root}?c={CONVERSATION}"
    page.goto(saved_chat)
    expect(page.locator("#chat-title")).to_have_text("First chat")
    expect(page.locator("#account-name")).to_have_text(USER["username"])
    model = "anthropic/claude-opus-5-5"
    page.locator("#model-button").click()
    page.locator(f'[data-model="{model}"]').click()
    chat.box.fill("Draft for the stored chat")
    page.get_by_role("link", name="Plan").click()
    expect(page).to_have_url(f"{house_url}/plan/")
    assistant = page.get_by_role("link", name="Assistant")
    expect(assistant).to_have_attribute("href", f"/assistant/?c={CONVERSATION}")
    assistant.click()
    expect(page).to_have_url(saved_chat)
    expect(chat.box).to_have_value("Draft for the stored chat")
    expect(chat.send_button).to_be_enabled()
    expect(page.locator("#model-name")).to_contain_text("Opus")
    assert backend.asked("PUT", "/api/model") == [
        ("PUT", "/api/model", {"model_id": model, "conversation_id": CONVERSATION})
    ]

    # The active tab goes to its root, and both drafts survive SPA navigation.
    page.get_by_role("link", name="Assistant").click()
    expect(page).to_have_url(root)
    expect(chat.box).to_have_value("")
    expect(page.locator("#model-name")).to_contain_text("Opus")
    chat.box.fill("Draft for a new chat")
    page.locator(".conversation-item", has_text="First chat").click()
    expect(chat.box).to_have_value("Draft for the stored chat")
    chat.send_button.click()
    chat.wait_for_turn()
    assert chat.payload()["model_id"] == model
    page.reload()
    expect(chat.box).to_have_value("")
    page.locator("#new-chat-button").click()
    expect(chat.box).to_have_value("Draft for a new chat")
    context.close()


@pytest.mark.parametrize(
    ("system", "stored", "showing"),
    [
        # System on a dark phone: the server cannot know, the browser tells it.
        ("dark", None, "dark"),
        # A choice made before the cookie existed (0017): in storage, no cookie behind it.
        ("light", "dark", "dark"),
    ],
)
def test_a_page_drawn_on_the_server_draws_the_theme_showing(
    browser, boards_url, system, stored, showing
):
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
