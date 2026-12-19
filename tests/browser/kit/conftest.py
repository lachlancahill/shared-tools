"""
The real page in a real browser, against a faked user and a faked API.

Flask serves the real templates, scripts and CSP; every `/api/` answer is made up
here, and the chat stream is fed frame by frame from the test. What is being
tested is the browser's half of the turn lifecycle (research/0029, 0044, debug
2026-10-28), which nothing else runs (0022).

Opt-in, because it needs Playwright and a browser:

    uv run --group browser playwright install chromium webkit
    uv run --group browser pytest tests/browser
    BROWSER=webkit uv run --group browser pytest tests/browser
"""

import json
import threading
from unittest.mock import patch

import pytest

# The kit's test environment and AppConfig: imported before anything below, because
# chat_kit.constants reads the environment when it is imported.
from tests.kit.conftest import TEST_CONFIG

pytest.importorskip("playwright.sync_api", reason="uv run --group browser")

from playwright.sync_api import Page, expect  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from chat_kit import constants  # noqa: E402
from chat_kit.data.users import User  # noqa: E402

CONVERSATION = "conv-1"
USER = {
    "id": "u1",
    "username": "lachlan",
    "password": "x",
    "usage_cap": 50.0,
    "estimated_cost": 12.4,
}

# Stands in for `fetch` on POST /api/chat only: hands the page a stream the test
# writes to, and honours the abort signal the way the network does.
FAKE_STREAM = """
(() => {
  const real = window.fetch.bind(window);
  window.__turns = [];
  window.fetch = (url, options = {}) => {
    if (url !== '/api/chat') return real(url, options);
    const encoder = new TextEncoder();
    let controller;
    const body = new ReadableStream({ start(c) { controller = c; } });
    const turn = {
      payload: JSON.parse(options.body),
      aborted: false,
      push: (name, data) =>
        controller.enqueue(encoder.encode(`event: ${name}\\ndata: ${JSON.stringify(data)}\\n\\n`)),
      close: () => controller.close(),
      drop: () => controller.error(new TypeError('network')),
    };
    options.signal?.addEventListener('abort', () => {
      turn.aborted = true;
      try { controller.error(new DOMException('aborted', 'AbortError')); } catch { /* closed */ }
    });
    window.__turns.push(turn);
    return Promise.resolve(new Response(body, { status: 200 }));
  };
})();
"""


class Backend:
    """What the faked API answers with, and what it was asked."""

    def __init__(self):
        self.conversations = {}
        self.names = [{"id": CONVERSATION, "name": "First chat"}]
        self.live = {}
        self.projects = []
        self.files = []
        self.checks = {}
        self.model_id = TEST_CONFIG.default_model_id
        self.system_prompt = TEST_CONFIG.default_system_prompt
        self.efforts = {}
        self.calls = []
        # Paths to leave unanswered until released: {path: [route]}.
        self.held = {}

    def conversation(self, conversation_id=CONVERSATION, messages=(), **extra):
        self.conversations[conversation_id] = {
            "id": conversation_id,
            "name": "First chat",
            "title_pending": False,
            "system_prompt": "",
            "temperature": 1,
            "model_id": "anthropic/claude-sonnet-5-5",
            "effort": "",
            "code_enabled": False,
            "project": None,
            "live": None,
            "context_tokens": 1200,
            "messages": list(messages),
            **extra,
        }

    def asked(self, method, path):
        return [call for call in self.calls if call[:2] == (method, path)]

    def handle(self, route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        path = f"/{path}"
        body = None
        if request.post_data:
            try:
                body = json.loads(request.post_data)
            except ValueError:
                body = None
        self.calls.append((request.method, path, body))
        if path in self.held:
            self.held[path].append(route)
            return
        if "/files/" in path:
            # Bytes, as the download routes serve every file.
            route.fulfill(content_type="application/octet-stream", body="# Notes")
            return
        status, data = self.answer(request.method, path, body)
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    def release(self, path):
        for route in self.held.pop(path):
            status, data = self.answer(route.request.method, path, None)
            route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    def answer(self, method, path, body):
        parts = path.strip("/").split("/")[1:]
        match (method, *parts):
            case ("GET", "bootstrap"):
                return 200, {
                    "username": USER["username"],
                    "is_admin": True,
                    "usage_cap": USER["usage_cap"],
                    "total_cost": USER["estimated_cost"],
                    "usage_percentage": 25,
                    "settings": {
                        "model_id": self.model_id,
                        "efforts": self.efforts,
                        "temperature": 1,
                        "system_prompt": self.system_prompt,
                    },
                    "prompts": [{"id": "p1", "name": "Terse", "text": "Be brief."}],
                    "conversations": {"items": self.names, "next_cursor": None},
                    "projects": self.projects,
                }
            case ("GET", "csrf"):
                return 200, {"token": "fresh"}
            case ("PUT", "model"):
                self.model_id = body["model_id"]
                if body["conversation_id"] is not None:
                    self.conversations[body["conversation_id"]]["model_id"] = self.model_id
                return 200, {"model_id": self.model_id}
            case ("GET", "conversations", _, "citations"):
                return 200, {"checks": self.checks}
            case ("GET", "conversations"):
                return 200, {"items": self.names, "next_cursor": None}
            case ("GET", "conversations", "names"):
                return 200, {"items": [{**n, "project_id": None} for n in self.names]}
            case ("GET", "conversations", conversation_id):
                found = self.conversations.get(conversation_id)
                return (200, found) if found else (404, {"error": "Not found"})
            case ("PATCH", "conversations", _):
                return 200, {"status": "ok", "name": body["name"]}
            case ("DELETE", "conversations", conversation_id):
                self.names = [n for n in self.names if n["id"] != conversation_id]
                return 200, {"status": "ok"}
            case ("POST", "conversations", _, "title"):
                return 200, {"name": "Named"}
            case ("POST", "chat", _, "queue"):
                return 200, {"queued": True, "id": "q1"}
            case ("POST", "chat", _, "stop"):
                return 200, {"stopped": True}
            case ("GET", "chat", conversation_id, "live"):
                return 200, {"live": self.live.get(conversation_id), "name": "First chat"}
            case ("GET", "projects"):
                return 200, {"items": self.projects}
            case ("GET", "projects", _, "conversations"):
                return 200, {"items": []}
            case ("GET", "projects", _, "files"):
                return 200, {"items": self.files}
            case ("GET", "prompts"):
                return 200, {"items": [{"id": "p1", "name": "Terse", "text": "Be brief."}]}
        return 200, {}


class Chat:
    """The chat page, in the words the tests are written in."""

    def __init__(self, page: Page, base: str, backend: Backend):
        self.page = page
        self.base = base
        self.backend = backend
        self.box = page.locator("#message-input")
        self.send_button = page.locator("#send-button")
        self.stop_button = page.locator("#stop-button")
        self.answers = page.locator(".message-assistant")
        self.questions = page.locator(".message-user")
        self.toast = page.locator("#toast")

    def open(self, conversation_id=None):
        path = f"/?c={conversation_id}" if conversation_id else "/"
        self.page.goto(self.base + path)
        # Navigation resolves before anything may be sent (research/0064).
        self.page.wait_for_function(
            "() => window.__turns && !document.body.hasAttribute('data-navigating')"
        )
        # And the user's own settings (startup.js).
        expect(self.page.locator("#account-name")).to_have_text(USER["username"])
        return self

    def transcript(self):
        """The words of every message, in order, once everything due has been drawn."""
        expect(self.stop_button).to_be_hidden()
        self.page.evaluate("() => new Promise(r => setTimeout(r, 100))")
        return self.page.evaluate(
            "() => [...document.querySelectorAll('.message')].map(m => ["
            "...m.querySelectorAll('.message-content')].map(c => c.textContent.trim()).join(''))"
        )

    def step(self, text):
        return self.page.locator(".step", has_text=text)

    def open_step(self, text):
        self.page.locator(".activity", has=self.step(text)).locator("> summary").click()
        self.step(text).locator("summary").click()
        return self.step(text)

    def delete_chat(self, name):
        row = self.page.locator(".sidebar .conversation-item", has_text=name)
        row.hover()
        row.get_by_role("button", name="Options for").click()
        self.page.get_by_role("menuitem", name="Delete").click()

    def send(self, text):
        self.box.fill(text)
        self.box.press("Enter")

    def wait_for_turn(self, index=0):
        self.page.wait_for_function(f"() => window.__turns.length > {index}")

    def push(self, name, data, index=-1):
        self.page.evaluate("([i, n, d]) => window.__turns.at(i).push(n, d)", [index, name, data])

    def close(self, index=-1):
        self.page.evaluate("(i) => window.__turns.at(i).close()", index)

    def drop(self, index=-1):
        self.page.evaluate("(i) => window.__turns.at(i).drop()", index)

    def payload(self, index=-1):
        return self.page.evaluate("(i) => window.__turns.at(i).payload", index)

    def start(self, text="Hello", *, is_new=True):
        """Send, and answer with the turn's first frame."""
        before = self.page.evaluate("() => window.__turns.length")
        self.send(text)
        self.wait_for_turn(before)
        self.push(
            "meta",
            {
                "conversation_id": CONVERSATION,
                "name": "First chat",
                "is_new": is_new,
                "message_id": "m1",
            },
        )

    def done(self, **extra):
        self.push(
            "done",
            {
                "cost": 0.01,
                "total_cost": 12.41,
                "usage_percentage": 24.8,
                "stopped": False,
                "answer_id": "a1",
                "context_tokens": 2000,
                **extra,
            },
        )
        self.close()


@pytest.fixture(scope="session")
def base_url():
    from chat_kit.app import create_app

    # The page draws these only where the feature is configured.
    constants.SANDBOX_BASE_URL = "https://sandbox.invalid"
    constants.PROJECTS_AVAILABLE = True
    app = create_app(TEST_CONFIG)
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    user = User(dict(USER))
    with patch("flask_login.utils._get_user", return_value=user):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


# `browser` is the parent conftest's: one Playwright per run, shared with chat-ui's tests.


@pytest.fixture
def backend():
    return Backend()


@pytest.fixture
def context_options():
    return {"viewport": {"width": 1440, "height": 900}}


@pytest.fixture
def chat(browser, base_url, backend, context_options):
    context = browser.new_context(**context_options)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(FAKE_STREAM)
    page.route("**/api/**", backend.handle)
    yield Chat(page, base_url, backend)
    context.close()
    assert not errors, errors
