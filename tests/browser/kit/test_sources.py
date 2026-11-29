"""The three marks beside an answer's links, and when none is shown (D18)."""

from playwright.sync_api import expect

from tests.browser.kit.conftest import CONVERSATION
from tests.browser.kit.test_turns import answer, user

SEARCH = {
    "type": "tool",
    "name": "web_search",
    "arguments": {"query": "kea"},
    "characters": 20,
    "preview": "Search results",
    "sources": [{"url": "https://www.kea.org/seen", "title": "Kea seen", "kind": "search"}],
}
OPENED = {
    "type": "tool",
    "name": "fetch_url",
    "arguments": {"url": "https://kea.org/read"},
    "characters": 9000,
    "preview": "Kea are parrots.",
    "sources": [{"url": "https://kea.org/read", "title": "", "kind": "open", "status": 200}],
}
TEXT = (
    "[Read](http://www.kea.org/read/?utm_source=x#top), [seen](https://kea.org/seen),"
    " [mine](https://kea.org/mine) and https://kea.org/guessed."
)
QUESTION = user("Is https://kea.org/mine right?")


def marks(chat):
    return chat.page.locator(".source-mark").evaluate_all(
        "marks => marks.map(m => m.getAttribute('aria-label').split(':')[0])"
    )


def stored(chat, *tools):
    segments = [*tools, {"type": "text", "text": TEXT}]
    chat.backend.conversation(messages=[QUESTION, answer(TEXT, segments=segments)])
    chat.open(CONVERSATION)
    expect(chat.answers).to_have_count(1)


def test_each_link_says_whether_the_model_saw_it(chat):
    stored(chat, SEARCH, OPENED)
    assert marks(chat) == [
        "Opened in this chat",
        "Seen in search results",
        "You gave this address",
        "Not searched for or opened here",
    ]
    # A bare address is named by its host.
    expect(chat.page.get_by_role("link", name="kea.org", exact=True)).to_be_visible()


def test_a_live_answer_has_the_same_marks(chat):
    chat.open()
    chat.start("Is https://kea.org/mine right?")
    for tool in (SEARCH, OPENED):
        chat.push("tool", {"name": tool["name"], "arguments": tool["arguments"]})
        chat.push("tool_result", tool)
    chat.push("delta", {"text": TEXT})
    chat.done()
    expect(chat.page.locator(".source-mark")).to_have_count(4)
    live = marks(chat)
    stored(chat, SEARCH, OPENED)
    assert live == marks(chat)


def test_an_older_chat_is_never_accused(chat):
    """A web call stored before sources were kept says nothing about what was seen."""
    older = {k: v for k, v in SEARCH.items() if k != "sources"}
    stored(chat, older, OPENED)
    assert marks(chat) == ["Opened in this chat", "You gave this address"]


def test_the_sources_view_shows_what_was_read(chat):
    stored(chat, SEARCH, OPENED)
    chat.page.locator(".source-mark").first.click()
    expect(chat.page.locator("#source-card")).to_contain_text("for you to judge")
    chat.page.get_by_role("button", name="Show all sources").click()
    panel = chat.page.locator("#panel")
    expect(panel).to_contain_text("Linked in this answer")
    panel.get_by_text("What the model read").first.click()
    expect(panel).to_contain_text("Kea are parrots.")
    expect(panel).to_contain_text("The first 16 of 9,000 characters")
