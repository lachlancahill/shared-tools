"""The turn lifecycle as a browser sees it. Each test guards something that has broken."""

import re

from playwright.sync_api import expect

from tests.browser.kit.conftest import CONVERSATION

LONG = "\n\n".join(f"Paragraph {n} of a long answer that fills the screen." for n in range(80))


def user(text, message_id="m1", **extra):
    return {"id": message_id, "role": "user", "content": text, **extra}


def answer(text, message_id="a1", segments=None, **extra):
    return {
        "id": message_id,
        "role": "assistant",
        "content": text,
        "thinking": "",
        "segments": segments or [{"type": "text", "text": text}],
        "images": [],
        "queue_id": "",
        "cost": 0.01,
        **extra,
    }


def scroll_gap(chat):
    return chat.page.evaluate(
        "() => { const m = document.getElementById('messages');"
        " return m.scrollHeight - m.scrollTop - m.clientHeight; }"
    )


def test_a_turn_streams_and_takes_its_address(chat):
    chat.open()
    chat.start("What is it?")
    chat.push("delta", {"text": "It is **this**."})
    expect(chat.answers.last.locator("strong")).to_have_text("this")
    expect(chat.stop_button).to_be_visible()
    chat.done()
    expect(chat.stop_button).to_be_hidden()
    expect(chat.page).to_have_url(re.compile(rf"\?c={CONVERSATION}$"))
    expect(chat.page.locator(f'.sidebar [data-id="{CONVERSATION}"]')).to_have_count(1)
    expect(chat.page).to_have_title(re.compile("Named|First chat"))


def test_blank_effort_still_sends_nothing(chat):
    chat.open()
    chat.start()
    assert chat.payload()["effort"] == ""


def test_a_queued_follow_up_splits_the_turn(chat):
    chat.open()
    chat.start("One")
    chat.push("delta", {"text": "First answer"})
    chat.send("Two")
    expect(chat.questions).to_have_count(2)
    expect(chat.page.locator(".message-queued")).to_have_count(1)
    chat.page.wait_for_timeout(100)
    chat.push("queued", {"message": "Two", "id": "q1", "message_id": "m2", "answer_id": "a0"})
    chat.push("delta", {"text": "Second answer"})
    expect(chat.page.locator(".message-queued")).to_have_count(0)
    chat.done()
    assert chat.transcript() == ["One", "First answer", "Two", "Second answer"]


def test_two_follow_ups_at_one_boundary_share_one_answer(chat):
    chat.open()
    chat.start("One")
    chat.push("delta", {"text": "First answer"})
    for number in ("Two", "Three"):
        chat.push(
            "queued", {"message": number, "id": number, "message_id": number, "answer_id": "a0"}
        )
    chat.push("delta", {"text": "Last answer"})
    chat.done()
    assert chat.transcript() == ["One", "First answer", "Two", "Three", "Last answer"]


def test_an_undelivered_follow_up_returns_to_the_composer(chat):
    chat.open()
    chat.start("One")
    chat.push("delta", {"text": "Answer"})
    chat.send("Never taken")
    expect(chat.page.locator(".message-queued")).to_have_count(1)
    chat.done()
    expect(chat.box).to_have_value("Never taken")
    expect(chat.page.locator(".message-queued")).to_have_count(0)


def test_stop_asks_the_server_and_waits_for_it_to_confirm(chat):
    chat.open()
    chat.start()
    chat.push("delta", {"text": "Half an"})
    chat.stop_button.click()
    chat.page.wait_for_timeout(200)
    assert chat.backend.asked("POST", f"/api/chat/{CONVERSATION}/stop")
    chat.done(stopped=True)
    expect(chat.stop_button).to_be_hidden()
    assert not chat.page.evaluate("() => window.__turns[0].aborted")


def test_stop_lets_go_of_a_silent_turn(chat):
    chat.open()
    chat.start()
    chat.stop_button.click()
    expect(chat.stop_button).to_be_hidden(timeout=8000)
    assert chat.page.evaluate("() => window.__turns[0].aborted")
    expect(chat.box).to_be_focused()


def test_a_dropped_stream_is_followed_and_opened_steps_stay_open(chat):
    chat.open()
    chat.start()
    segments = [
        {"type": "thinking", "text": "Considering."},
        {
            "type": "tool",
            "name": "web_search",
            "arguments": {"query": "kea"},
            "characters": 9,
            "preview": "a result\n",
        },
    ]
    live = {"part": 0, "segments": segments, "updated_at": "1"}
    chat.backend.live[CONVERSATION] = live
    chat.backend.conversation(messages=[user("Hello")], live=live)
    chat.drop()
    expect(chat.toast).to_contain_text("Reconnected")
    step = chat.open_step("kea")
    expect(step).to_have_attribute("open", "")
    # What was asked for shows above what came back (shared-tools 0022 D4).
    expect(step.locator(".step-section")).to_have_text(["Request", "Result"])
    expect(step.locator(".step-output")).to_have_text(["query: kea", "a result"])
    chat.backend.live[CONVERSATION] = {
        "part": 0,
        "segments": [*segments, {"type": "text", "text": "Found it."}],
        "updated_at": "2",
    }
    expect(chat.answers.last.locator(".message-content")).to_have_text("Found it.")
    expect(chat.step("kea")).to_have_attribute("open", "")

    chat.backend.live[CONVERSATION] = None
    chat.backend.conversation(messages=[user("Hello"), answer("Found it.")])
    expect(chat.stop_button).to_be_hidden()
    expect(chat.answers).to_have_count(1)


def test_scrolling_up_mid_stream_holds_and_returning_follows(chat):
    chat.backend.conversation(messages=[user("Before", "m0"), answer(LONG, "a0")])
    chat.open(CONVERSATION)
    chat.start(is_new=False)
    chat.push("delta", {"text": LONG})
    chat.page.wait_for_timeout(200)
    assert scroll_gap(chat) < 5
    chat.page.locator("#messages").hover()
    chat.page.mouse.wheel(0, -300)
    chat.page.wait_for_timeout(200)
    top = chat.page.evaluate("() => document.getElementById('messages').scrollTop")
    chat.push("delta", {"text": "\n\n" + LONG})
    chat.page.wait_for_timeout(200)
    assert abs(chat.page.evaluate("() => document.getElementById('messages').scrollTop") - top) < 2
    chat.page.get_by_role("button", name="Jump to latest").click()
    chat.page.wait_for_timeout(600)
    assert scroll_gap(chat) < 5
    chat.push("delta", {"text": "\n\nAnd the end."})
    chat.page.wait_for_timeout(200)
    assert scroll_gap(chat) < 5


def test_editing_cuts_the_thread_and_keeps_attachments(chat):
    question = '<file name="a.txt" note="text, 3 characters">\nabc\n</file>\n\nRead it'
    chat.backend.conversation(
        messages=[user(question, "m0"), answer("First"), user("More", "m2"), answer("Second", "a2")]
    )
    chat.open(CONVERSATION)
    chat.questions.first.hover()
    chat.questions.first.get_by_role("button", name="Edit").click()
    editor = chat.page.get_by_label("Edit your message")
    expect(editor).to_have_value("Read it")
    editor.fill("Read it again")
    editor.press("Enter")
    chat.wait_for_turn()
    payload = chat.payload()
    assert payload["edit_message_id"] == "m0"
    assert payload["message"] == "Read it again"
    expect(chat.questions).to_have_count(1)
    expect(chat.questions.first).to_contain_text("a.txt")
    chat.push(
        "meta",
        {"conversation_id": CONVERSATION, "name": "x", "is_new": False, "message_id": "m9"},
    )
    chat.push("delta", {"text": "New"})
    chat.done()
    expect(chat.answers).to_have_count(1)


def test_a_slow_load_never_replaces_a_newer_click(chat):
    chat.backend.names = [{"id": "slow", "name": "Slow"}, {"id": "quick", "name": "Quick"}]
    chat.backend.conversation("slow", [user("from slow")])
    chat.backend.conversation("quick", [user("from quick")])
    chat.backend.held["/api/conversations/slow"] = []
    chat.open()
    chat.page.get_by_role("button", name="Slow", exact=True).click()
    chat.page.get_by_role("button", name="Quick", exact=True).click()
    expect(chat.questions).to_contain_text("from quick")
    chat.backend.release("/api/conversations/slow")
    chat.page.wait_for_timeout(200)
    expect(chat.questions).to_contain_text("from quick")


def test_deleting_the_open_chat_leaves_a_new_one(chat):
    chat.backend.conversation(messages=[user("Hello"), answer("Hi")])
    chat.open(CONVERSATION)
    chat.delete_chat("First chat")
    expect(chat.page.locator(".message")).to_have_count(0)
    expect(chat.page).to_have_url(re.compile(r"/$"))
    assert chat.backend.asked("DELETE", f"/api/conversations/{CONVERSATION}")


def test_a_streamed_answer_and_its_stored_copy_are_the_same_html(chat):
    """Live, followed, reloaded and stored all draw through one renderer."""
    text = (
        "Intro with [a link][1].\n\n| a | b |\n|---|---:|\n| 1 | 2 |\n\n```python\nx = 1\n```\n\n"
        "It costs $5, not $10, and \\(x^2\\).\n\n$$E = mc^2$$\n\n- one\n- two\n\n"
        "[1]: https://example.org/late\n"
    )
    tool = {"name": "web_search", "arguments": {"query": "kea"}}
    result = {"name": "web_search", "characters": 9, "preview": "a result\n", "seconds": 2.0}
    segments = [
        {"type": "thinking", "text": "Hmm.", "seconds": 4.2},
        {"type": "tool", **tool, **result},
        {"type": "text", "text": text},
    ]
    chat.open()
    chat.start()
    chat.push("thinking", {"text": "Hmm."})
    chat.push("thinking_done", {"seconds": 4.2})
    chat.push("tool", tool)
    chat.push("tool_result", result)
    for start in range(0, len(text), 7):
        chat.push("delta", {"text": text[start : start + 7]})
        if start % 35 == 0:
            chat.page.wait_for_timeout(20)
    chat.done()

    def drawn():
        expect(chat.stop_button).to_be_hidden()
        expect(chat.page.locator(".hljs-number, [data-highlighted]").first).to_be_attached()
        expect(chat.page.locator("math")).to_have_count(2)
        return chat.page.evaluate(
            "() => document.querySelector('.message-assistant .message-timeline').innerHTML"
            '.replace(/ data-segment="\\d+"| style=""/g, "")'
        )

    streamed = drawn()
    expect(chat.page.locator(".activity-label")).to_have_text("Thought and searched the web · 6s")

    # Followed from a snapshot by a browser that was not on the connection.
    live = {"part": 0, "segments": segments, "updated_at": "1"}
    chat.backend.live[CONVERSATION] = live
    chat.backend.conversation(messages=[user("Hello")], live=live)
    chat.page.reload()
    expect(chat.answers.last.locator("table")).to_be_visible()

    chat.backend.live[CONVERSATION] = None
    chat.backend.conversation(messages=[user("Hello"), answer(text, segments=segments)])
    assert drawn() == streamed
    chat.page.reload()
    expect(chat.answers).to_have_count(1)
    assert drawn() == streamed


def test_a_failed_turn_says_so_in_the_turn_and_can_be_tried_again(chat):
    chat.open()
    chat.start("Hello")
    chat.push("delta", {"text": "Half"})
    chat.backend.conversation(messages=[user("Hello"), answer("Half", stopped=True)])
    chat.push("error", {"message": "The model failed to respond."})
    chat.close()
    error = chat.page.get_by_role("alert")
    expect(error).to_contain_text("The model failed to respond.")
    expect(chat.answers).to_contain_text("Half")
    error.get_by_role("button", name="Try again").click()
    chat.wait_for_turn(1)
    assert chat.payload()["edit_message_id"] == "m1"
    expect(chat.questions).to_have_count(1)


def test_a_refused_message_stays_on_screen_and_can_be_sent_again(chat):
    chat.backend.conversation(messages=[user("Before", "m0"), answer("Yes")])
    chat.open(CONVERSATION)
    chat.send("Refuse me")
    chat.wait_for_turn()
    chat.push("error", {"message": "You have reached your usage limit."})
    chat.close()
    expect(chat.page.get_by_role("alert")).to_contain_text("usage limit")
    expect(chat.questions.last).to_contain_text("Refuse me")
    chat.page.get_by_role("button", name="Try again").last.click()
    chat.wait_for_turn(1)
    assert chat.payload()["message"] == "Refuse me"
    expect(chat.page.get_by_role("alert")).to_have_count(0)


def test_try_again_is_on_the_last_answer_only(chat):
    chat.backend.conversation(
        messages=[user("One", "m0"), answer("First"), user("Two", "m2"), answer("Second", "a2")]
    )
    chat.open(CONVERSATION)
    chat.answers.first.hover()
    expect(chat.answers.first.get_by_role("button", name="Try again")).to_be_hidden()
    chat.answers.last.get_by_role("button", name="Try again").click()
    chat.wait_for_turn()
    assert chat.payload()["edit_message_id"] == "m2"
    assert chat.payload()["message"] == "Two"
    expect(chat.answers.first).to_contain_text("First")


def test_the_question_goes_to_the_top_and_a_short_answer_does_not_move_it(chat):
    chat.backend.conversation(messages=[user("Before", "m0"), answer(LONG, "a0")])
    chat.open(CONVERSATION)
    chat.start("Now", is_new=False)
    chat.push("delta", {"text": "Short."})
    chat.page.wait_for_timeout(200)

    def top():
        return chat.page.evaluate(
            "() => { const top = (e) => e.getBoundingClientRect().top;"
            " const question = [...document.querySelectorAll('.message-user')].at(-1);"
            " return top(question) - top(document.getElementById('messages')); }"
        )

    assert top() < 60
    before = top()
    chat.done()
    chat.page.wait_for_timeout(200)
    assert abs(top() - before) < 2


def test_html_in_an_answer_cannot_pass_for_part_of_the_page(chat):
    """The page finds its own parts by class and id, and menus by attribute."""
    html = (
        'Before <button popovertarget="kit-nav-menu" id="toast" data-model="x">x</button>'
        '\n\n<div class="message-content file-card-open">inside</div>\n\nAfter'
    )
    chat.backend.conversation(messages=[user("Hi"), answer(html)])
    chat.open(CONVERSATION)
    expect(chat.answers).to_contain_text("After")
    expect(chat.answers.locator(".message-content")).to_have_count(1)
    body = chat.answers.locator(".message-content")
    expect(body.locator("[popovertarget], [id], [data-model], .file-card-open")).to_have_count(0)


def test_a_citation_is_marked_at_the_end_of_its_words_in_any_block(chat):
    """`end` counts in the stored content, whichever way its blocks were joined."""
    first, second = "I will look.", "See Smith v Jones [2007] NZSC 7 for it."
    content = f"{first}\n\n{second}"
    end = content.index("NZSC 7") + len("NZSC 7")
    check = {
        "type": "citation_check",
        "status": "checked",
        "citations": [{"text": "x", "status": "verified", "end": end, "badges": []}],
    }
    tool = {"type": "tool", "name": "nz_read", "arguments": {}, "characters": 1, "preview": "x"}
    segments = [{"type": "text", "text": first}, tool, {"type": "text", "text": second}, check]
    chat.backend.conversation(messages=[user("Hi"), answer(content, segments=segments)])
    chat.open(CONVERSATION)
    body = chat.answers.locator(".message-content").last
    expect(body).to_have_text("See Smith v Jones [2007] NZSC 7\u2713 for it.")


def test_a_chat_opens_at_its_end_though_it_is_still_being_drawn(chat):
    """Safari moves the view up when a formula is swapped in, which is not the reader."""
    text = LONG[:2500] + "\n\nMean \\(\\bar{x}\\)\n\n$$E = mc^2$$\n\n```python\nx = 1\n```"
    chat.backend.conversation(
        messages=[m for n in range(3) for m in (user("Q", f"m{n}"), answer(text, f"a{n}"))]
    )
    chat.open(CONVERSATION)
    expect(chat.page.locator("math")).to_have_count(6)
    chat.page.wait_for_timeout(400)
    assert scroll_gap(chat) < 5
