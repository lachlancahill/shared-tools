"""The frame around a conversation: the sidebar's edge, menus, search, the panel."""

import re

from playwright.sync_api import expect

from tests.browser.kit.conftest import CONVERSATION
from tests.browser.kit.test_turns import answer, user


def sidebar_width(chat):
    return round(
        chat.page.evaluate("() => document.getElementById('sidebar').getBoundingClientRect().width")
    )


def drag(chat, to):
    chat.page.mouse.move(sidebar_width(chat), 400)
    chat.page.mouse.down()
    chat.page.mouse.move(to, 400, steps=8)
    chat.page.wait_for_timeout(60)
    chat.page.mouse.up()
    chat.page.wait_for_timeout(60)


def test_the_sidebar_drags_and_remembers(chat):
    chat.open()
    assert sidebar_width(chat) == 264
    drag(chat, 350)
    assert abs(sidebar_width(chat) - 350) <= 2
    chat.page.reload()
    assert abs(sidebar_width(chat) - 350) <= 2
    drag(chat, 900)
    assert sidebar_width(chat) == 440


def test_the_sidebar_resizes_and_hides_from_the_keyboard(chat):
    chat.open()
    edge = chat.page.get_by_role("separator", name="Resize sidebar")
    edge.focus()
    edge.press("ArrowRight")
    edge.press("Shift+ArrowRight")
    chat.page.wait_for_timeout(60)
    assert sidebar_width(chat) == 264 + 8 + 32
    edge.press("Home")
    chat.page.wait_for_timeout(60)
    assert sidebar_width(chat) == 200
    edge.press("Enter")
    expect(chat.page.locator("#sidebar")).to_be_hidden()
    chat.page.reload()
    expect(chat.page.locator("#sidebar")).to_be_hidden()
    chat.page.get_by_role("button", name="Show sidebar").click()
    expect(chat.page.locator("#sidebar")).to_be_visible()


def test_dragging_past_the_edge_hides_the_sidebar(chat):
    chat.open()
    drag(chat, 40)
    expect(chat.page.locator("#sidebar")).to_be_hidden()


def test_a_chat_is_renamed_and_deleted_from_its_menu(chat):
    chat.open()
    row = chat.page.locator(".sidebar .conversation-item", has_text="First chat")
    row.hover()
    row.get_by_role("button", name="Options for").click()
    chat.page.get_by_role("menuitem", name="Rename").click()
    box = chat.page.get_by_label("Chat name")
    box.fill("Better name")
    box.press("Enter")
    expect(chat.page.locator(".sidebar .conversation-item")).to_have_count(1)
    chat.page.wait_for_timeout(100)
    (call,) = chat.backend.asked("PATCH", f"/api/conversations/{CONVERSATION}")
    assert call[2] == {"name": "Better name"}


def test_holding_shift_deletes_without_the_menu(chat):
    chat.backend.names = [{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}]
    chat.open()
    row = chat.page.locator(".sidebar .conversation-item", has_text="Alpha")
    row.hover()
    row.get_by_role("button", name="Options for").click(modifiers=["Shift"])
    expect(chat.page.locator(".sidebar .conversation-item")).to_have_count(1)
    expect(chat.page.locator("#item-menu")).to_be_hidden()
    assert chat.backend.asked("DELETE", "/api/conversations/a")


def test_one_menu_opens_after_another_and_escape_closes_it(chat):
    chat.backend.names = [{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}]
    chat.open()
    menu = chat.page.locator("#item-menu")
    for name in ("Beta", "Alpha"):  # its menu opens below, over the row it would hide
        row = chat.page.locator(".sidebar .conversation-item", has_text=name)
        row.hover()
        row.get_by_role("button", name="Options for").click()
        expect(menu).to_be_visible()
    row.get_by_role("button", name="Options for").click()
    expect(menu).to_be_hidden()
    row.get_by_role("button", name="Options for").click()
    chat.page.keyboard.press("Escape")
    expect(menu).to_be_hidden()


def test_escape_stops_a_turn_only_when_nothing_is_open(chat):
    chat.open()
    chat.start()
    chat.page.locator("#add-button").click()
    chat.page.keyboard.press("Escape")
    chat.page.wait_for_timeout(100)
    assert not chat.backend.asked("POST", f"/api/chat/{CONVERSATION}/stop")
    chat.page.keyboard.press("Escape")
    chat.page.wait_for_timeout(100)
    assert chat.backend.asked("POST", f"/api/chat/{CONVERSATION}/stop")


def test_search_finds_a_chat_by_any_words_of_its_name(chat):
    chat.backend.names = [{"id": "a", "name": "2026 tax return"}, {"id": "b", "name": "Garden"}]
    chat.backend.conversation("a", [user("the tax one")])
    chat.open()
    chat.page.keyboard.press("ControlOrMeta+k")
    chat.page.get_by_role("combobox").fill("tax 2026")
    expect(chat.page.get_by_role("option")).to_have_count(1)
    chat.page.keyboard.press("Enter")
    expect(chat.questions).to_contain_text("the tax one")


def test_every_setting_is_reached_from_the_composer(chat):
    chat.open()
    chat.page.locator("#model-button").click()
    chat.page.get_by_role("menuitemradio", name=re.compile("Opus")).click()
    chat.page.get_by_role("button", name="Max", exact=True).click()
    chat.page.keyboard.press("Escape")
    chat.page.locator("#add-button").click()
    chat.page.get_by_role("menuitemcheckbox", name=re.compile("Code environment")).click()
    chat.page.get_by_role("menuitem", name=re.compile("Prompt")).click()
    chat.page.get_by_role("button", name="Terse").click()
    chat.page.get_by_role("button", name="Done").click()
    expect(chat.page.locator("#code-chip")).to_be_visible()
    expect(chat.page.locator("#prompt-chip")).to_contain_text("Terse")
    chat.start()
    payload = chat.payload()
    assert payload["model_id"] == "anthropic/claude-opus-5-6"
    assert payload["effort"] == "max"
    assert payload["code_enabled"] is True
    assert payload["system_prompt"] == "Be brief."


def test_a_model_opens_at_the_effort_last_used_on_it(chat):
    """Each model keeps its own level: Opus's Max survives a turn on a model without it."""
    chat.backend.efforts = {"anthropic/claude-opus-5-6": "max"}
    chat.open()
    chat.page.locator("#model-button").click()
    chat.page.get_by_role("menuitemradio", name=re.compile("Opus")).click()
    chat.page.keyboard.press("Escape")
    chat.start()
    assert chat.payload()["effort"] == "max"


def test_a_project_chat_has_code_on_and_refuses_a_model_without_tools(chat):
    chat.backend.conversation(
        messages=[user("Hi"), answer("Hello")], project={"id": "p1", "name": "Tenancy"}
    )
    chat.open(CONVERSATION)
    expect(chat.page.locator("#code-chip")).to_be_disabled()
    expect(chat.page.locator("#project-chip")).to_have_text("Tenancy")
    chat.start(is_new=False)
    assert chat.payload()["code_enabled"] is True


# Firefox empties the clipboard of a made-up event, so the event is given one.
PASTE = """(text) => {
  const event = new Event('paste', { bubbles: true, cancelable: true });
  Object.defineProperty(event, 'clipboardData', { value: { files: [], getData: () => text } });
  document.getElementById('message-input').dispatchEvent(event);
}"""


def test_a_long_paste_is_a_chip_and_is_sent_whole(chat):
    chat.open()
    long = "All work and no play. " * 6000
    chat.page.evaluate(PASTE, long)
    chip = chat.page.locator(".composer-file")
    expect(chip).to_contain_text("132,000 characters")
    expect(chip).to_contain_text("Code can work on this exactly")
    expect(chat.send_button).to_be_enabled()
    chat.start("Summarise it")
    payload = chat.payload()
    assert payload["pastes"] == [long]
    assert payload["message"] == "Summarise it"
    assert payload["code_enabled"] is False
    expect(chat.questions.first).to_contain_text("Pasted text 1")


def test_a_paste_can_go_back_in_the_box(chat):
    chat.open()
    chat.box.fill("Before ")
    chat.page.evaluate(PASTE, "x" * 5000)
    chat.page.get_by_role("button", name="Show in box").click()
    expect(chat.box).to_have_value("Before " + "x" * 5000)
    expect(chat.page.locator(".composer-file")).to_have_count(0)


def test_a_message_too_large_to_store_is_refused_before_it_is_sent(chat):
    chat.open()
    chat.page.evaluate(PASTE, "x" * 700_000)
    chat.send_button.click()
    expect(chat.toast).to_contain_text("Attach the text as a file")
    assert chat.page.evaluate("() => window.__turns.length") == 0


def test_a_file_opens_beside_the_chat_and_goes_back_to_the_list(chat):
    chat.backend.files = [{"path": "notes.md", "bytes": 12}]
    chat.backend.conversation(
        messages=[user("Hi"), answer("Hello")], project={"id": "p1", "name": "Tenancy"}
    )
    chat.open(CONVERSATION)
    chat.page.locator("#files-toggle").click()
    chat.page.get_by_role("link", name="notes.md").click()
    expect(chat.page.locator("#panel")).to_contain_text("Notes")
    chat.page.get_by_role("button", name="Back to the list").click()
    expect(chat.page.get_by_role("link", name="notes.md")).to_be_visible()
    chat.page.keyboard.press("Escape")
    expect(chat.page.locator("#panel")).to_be_hidden()


def test_a_chosen_theme_is_there_from_the_first_paint(chat):
    chat.open()
    chat.page.locator(".kit-nav-account").click()
    chat.page.get_by_role("button", name="Dark").click()
    chat.page.reload(wait_until="commit")
    chat.page.wait_for_selector("body", state="attached")
    assert chat.page.evaluate("() => document.documentElement.dataset.theme") == "dark"


def test_a_message_typed_on_a_projects_page_starts_its_chat(chat):
    """The project page leaves it for the chat page, which sends it once."""
    chat.backend.projects = [{"id": "p1", "name": "Tenancy"}]
    chat.open()
    chat.page.evaluate("() => sessionStorage.setItem('draft:p1', 'What is overdue?')")
    chat.page.goto(chat.base + "/?p=p1")
    chat.wait_for_turn()
    assert chat.payload()["message"] == "What is overdue?"
    assert chat.payload()["project_id"] == "p1"
    chat.page.reload()
    chat.page.wait_for_timeout(300)
    assert chat.page.evaluate("() => window.__turns.length") == 0
