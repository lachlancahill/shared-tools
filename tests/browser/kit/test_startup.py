"""The page before and after its user's settings arrive, and one that has outlived its session."""

import json

from playwright.sync_api import expect

from tests.browser.kit.conftest import CONVERSATION, USER
from tests.browser.kit.test_turns import LONG, answer, user


def test_typing_is_open_before_the_settings_and_sending_is_not(chat, backend):
    """A message sent early would go out with the wrong model and prompt."""
    backend.model_id = "anthropic/claude-opus-5-5"
    backend.held["/api/bootstrap"] = []
    chat.page.goto(chat.base)
    chat.box.fill("Hello")
    expect(chat.send_button).to_be_disabled()
    chat.box.press("Enter")
    assert chat.page.evaluate("() => window.__turns.length") == 0
    backend.release("/api/bootstrap")
    expect(chat.page.locator("#account-name")).to_have_text(USER["username"])
    chat.box.press("Enter")
    chat.wait_for_turn()
    assert chat.payload()["model_id"] == "anthropic/claude-opus-5-5"


def test_a_chat_that_opens_first_keeps_its_own_settings(chat, backend):
    backend.conversation(
        messages=[user("Hi"), answer("Hello")], model_id="anthropic/claude-sonnet-5-5"
    )
    backend.model_id = "anthropic/claude-opus-5-5"
    backend.held["/api/bootstrap"] = []
    chat.page.goto(f"{chat.base}/?c={CONVERSATION}")
    expect(chat.answers).to_have_count(1)
    backend.release("/api/bootstrap")
    expect(chat.page.locator("#account-name")).to_have_text(USER["username"])
    chat.send("More")
    chat.wait_for_turn()
    assert chat.payload()["model_id"] == "anthropic/claude-sonnet-5-5"


def test_chat_restores_folds_and_reading_position_after_its_transcript_loads(chat, backend):
    backend.conversation(
        messages=[
            user("First question"),
            answer(
                LONG,
                segments=[
                    {"type": "thinking", "text": "Considering."},
                    {"type": "text", "text": LONG},
                ],
            ),
            user("Next question", message_id="m2"),
            answer(LONG, message_id="a2"),
        ],
    )
    chat.open(CONVERSATION)
    fold = chat.answers.first.locator("details.activity")
    fold.evaluate("(fold) => { fold.open = true; }")
    scroller = chat.page.locator("#messages")
    # Wait for the actual scroll event, not just for the scrollTop setter,
    # so WebKit has switched the transcript from following to reading.
    scroller.evaluate("""m => new Promise(resolve => {
      m.addEventListener('scroll', resolve, { once: true });
      m.dispatchEvent(new Event('wheel'));
      m.scrollTop = 320;
    })""")
    expect(scroller).to_have_js_property("scrollTop", 320)

    chat.page.reload()
    expect(fold).to_have_js_property("open", True)
    expect(scroller).to_have_js_property("scrollTop", 320)


def test_the_prompt_editor_never_restores_a_draft_into_a_different_prompt(chat):
    chat.page.goto(f"{chat.base}/settings")
    prompt = chat.page.get_by_role("button", name="Terse")
    editor = chat.page.get_by_role("textbox", name="Prompt text")
    prompt.click()
    editor.fill("An unfinished change to Terse")
    chat.page.get_by_role("button", name="New", exact=True).click()
    expect(editor).to_have_value("")
    editor.fill("A different, unsaved prompt")
    prompt.click()
    expect(editor).to_have_value("An unfinished change to Terse")
    profile = chat.page.get_by_role("textbox", name="About you")
    profile.fill("An independent draft")
    chat.page.reload()
    expect(prompt).to_have_attribute("aria-current", "true")
    expect(editor).to_have_value("An unfinished change to Terse")
    expect(profile).to_have_value("An independent draft")


def test_a_stale_page_gets_a_new_token_and_sends_again(chat, backend):
    """The refused request is repeated once with the new token; the user sees nothing."""
    chat.open()
    tokens = []
    real = backend.answer

    def refuse_old(route):
        tokens.append(route.request.headers["x-csrf-token"])
        if tokens[-1] == "fresh":
            status, data = real("POST", "/api/projects", {})
        else:
            status, data = 400, {"error": "This page was out of date.", "csrf": True}
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    chat.page.route("**/api/conversations/*", refuse_old)
    chat.delete_chat("First chat")
    expect(chat.page.locator(".sidebar .conversation-item", has_text="First chat")).to_have_count(0)
    chat.page.wait_for_timeout(200)
    assert len(tokens) == 2 and tokens[-1] == "fresh"
    # Log out is a form, and carries the new token too.
    assert chat.page.locator('input[name="csrf_token"]').input_value() == "fresh"


def test_a_signed_out_page_goes_to_sign_in(chat, backend):
    chat.page.route(
        "**/api/bootstrap",
        lambda route: route.fulfill(
            status=401, content_type="application/json", body='{"error": "Sign in to continue."}'
        ),
    )
    with chat.page.expect_request("**/login?next=*"):
        chat.page.goto(chat.base)


def test_citations_are_marked_after_the_chat_is_on_screen(chat, backend):
    """Beside marks on links, which the check's redraw must put back (research/0075, D18)."""
    words = "See Smith v Jones and [a page](https://example.com/a)."
    backend.conversation(
        messages=[
            user("Law?"),
            answer(
                words,
                segments=[
                    {
                        "type": "tool",
                        "name": "fetch_url",
                        "arguments": {"url": "https://example.com/a"},
                        "characters": 10,
                        "preview": "x",
                        "sources": [{"url": "https://example.com/a", "title": "A", "kind": "open"}],
                    },
                    {"type": "text", "text": words},
                    {"type": "citation_check", "status": "checking", "citations": []},
                ],
            ),
        ],
        checks_citations=True,
    )
    path = f"/api/conversations/{CONVERSATION}/citations"
    backend.held[path] = []
    chat.open(CONVERSATION)
    panel = chat.page.locator(".citation-check")
    expect(panel).to_contain_text("Checking citations")
    expect(chat.page.locator(".source-mark")).to_have_count(1)
    message_id = chat.answers.get_attribute("data-message-id")
    backend.checks = {
        message_id: {
            "type": "citation_check",
            "status": "checked",
            "snapshot": "2026",
            "citations": [
                {
                    "status": "verified",
                    "text": "Smith v Jones",
                    "end": words.index(" and"),
                    "badges": [],
                }
            ],
        }
    }
    backend.release(path)
    expect(panel).to_contain_text("1 recognized")
    expect(chat.page.locator(".citation-mark")).to_have_count(1)
    expect(chat.page.locator(".source-mark")).to_have_count(1)


def test_a_chat_opened_for_a_purpose_starts_with_its_skill(chat, backend):
    """`/?skill=&q=` (shared-tools 0010): the skill is shown, sent once, and can be dropped."""
    chat.page.goto(f"{chat.base}/?skill=images&q=Draw%20a%20boat")
    expect(chat.page.locator("#account-name")).to_have_text(USER["username"])
    chip = chat.page.locator("#skill-chip")
    expect(chip).to_have_text("images")
    expect(chat.box).to_have_value("Draw a boat")
    chat.start("Draw a boat")
    assert chat.payload()["skills"] == ["images"]
    expect(chip).to_be_hidden()

    # Dropped before sending, it is not sent.
    chat.page.goto(f"{chat.base}/?skill=images")
    expect(chat.page.locator("#account-name")).to_have_text(USER["username"])
    chip.click()
    expect(chip).to_be_hidden()
    chat.start("Hello")
    assert chat.payload()["skills"] == []
