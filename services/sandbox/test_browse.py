"""
The /browse endpoint: URL validation, and the single-shot browser contract.

The browser itself cannot run in a unit test - it is a ~1 GB download and a
real Firefox process. What is testable here is the contract around it: an
unsafe URL is refused before the browser is touched, a browser failure becomes
a readable result rather than a 500, the extraction note keeps the shape the
model is told to expect (research/0028), and the page's own links come back
with it - the gap that lost a real answer (research/debug/2026-08-23).

Run with `uv run --directory services/sandbox pytest`.
"""

import browse


def test_an_unsafe_url_is_refused_before_the_browser_is_touched(monkeypatch):
    launched = []
    monkeypatch.setattr(
        "fetch.socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.1", 80))]
    )
    monkeypatch.setattr(
        "camoufox.sync_api.Camoufox", lambda **kwargs: launched.append(1) or object()
    )

    result = browse.browse("http://evil.example.com/")

    assert result.text.startswith("Error:")
    assert result.status is None
    assert launched == []


def test_a_browser_failure_becomes_a_readable_result(monkeypatch):
    class _Boom:
        def __enter__(self):
            raise RuntimeError("browser crashed")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("camoufox.sync_api.Camoufox", lambda **kwargs: _Boom())

    result = browse.browse("https://example.com/")

    assert result.text.startswith("Error:")
    assert "could not render" in result.text
    assert "Try another source" in result.text


class _Page:
    """
    The parts of a Playwright page browse.py actually touches.

    `url` is what links are filtered against, so it is the *landed* URL rather
    than the requested one - a redirect to another host must not turn that
    host's links into "same host" ones.
    """

    def __init__(self, html, anchors=(), url="https://example.com/"):
        self._html = html
        self._anchors = [list(a) for a in anchors]
        self.url = url

    def goto(self, url, **kwargs):
        return _Response(200)

    def wait_for_load_state(self, state, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def content(self):
        return self._html

    def evaluate(self, script):
        return self._anchors


class _Response:
    def __init__(self, status):
        self.status = status


def _browser_serving(page):
    class _Browser:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def new_page(self):
            return page

    return lambda **kwargs: _Browser()


ARTICLE = "<html><body><article><h1>Title</h1><p>Rendered text.</p></article></body></html>"


def test_a_rendered_page_comes_back_with_its_note(monkeypatch):
    monkeypatch.setattr("camoufox.sync_api.Camoufox", _browser_serving(_Page(ARTICLE)))

    result = browse.browse("https://example.com/")

    assert "Rendered https://example.com/ in a browser" in result.text
    assert "Rendered text." in result.text
    assert "extracted" in result.text
    assert result.status == 200


def test_the_pages_own_links_come_back_with_the_text(monkeypatch):
    """
    The whole point of the link channel: a listing page's item URLs.

    trafilatura drops a product card's anchor as boilerplate, so before this the
    model could read a listing's titles and prices and had no way to link to
    one (research/debug/2026-08-23).
    """
    page = _Page(
        ARTICLE,
        anchors=[
            ["Cart", "https://example.com/cart"],  # too short - navigation
            ["Reference PG132 blower cooler kit", "https://example.com/item/1"],
            ["Reference PG132 blower cooler kit", "https://example.com/item/1"],  # duplicate
            ["Sponsored partner offer you did not want", "https://ads.example.net/x"],
            ["Reinforced backplate for PG132 boards", "https://example.com/item/2"],
        ],
    )
    monkeypatch.setattr("camoufox.sync_api.Camoufox", _browser_serving(page))

    result = browse.browse("https://example.com/")

    assert "Links on this page:" in result.text
    assert "https://example.com/item/1" in result.text
    assert "https://example.com/item/2" in result.text
    # Chrome, another host, and the repeat are all left out.
    assert "/cart" not in result.text
    assert "ads.example.net" not in result.text
    assert result.text.count("https://example.com/item/1") == 1


def test_links_are_capped_and_nav_does_not_eat_the_cap(monkeypatch):
    anchors = [["Nav", f"https://example.com/nav/{i}"] for i in range(60)]
    anchors += [[f"A real result number {i}", f"https://example.com/item/{i}"] for i in range(60)]
    monkeypatch.setattr("camoufox.sync_api.Camoufox", _browser_serving(_Page(ARTICLE, anchors)))

    result = browse.browse("https://example.com/")

    listed = [line for line in result.text.splitlines() if line.startswith("- ")]
    assert len(listed) == browse.MAX_LINKS
    assert all("/item/" in line for line in listed)


def test_a_refusal_status_is_reported_so_the_app_can_remember_it(monkeypatch):
    """
    A block page is still a rendered page; the status is what says it was a block.

    research/0014 rules out deciding that from the page's *text*, which is why
    the server's own status code is the signal - and why the chat app's per-turn
    memory keys on it (chat_kit/tools/web_memory.py in shared-tools).
    """
    page = _Page("<html><body><p>You have been blocked by network security.</p></body></html>")
    page.goto = lambda url, **kwargs: _Response(403)
    monkeypatch.setattr("camoufox.sync_api.Camoufox", _browser_serving(page))

    result = browse.browse("https://example.com/thread")

    assert result.status == 403
    assert "(HTTP 403)" in result.text


def test_a_page_with_no_text_and_no_links_says_so(monkeypatch):
    monkeypatch.setattr(
        "camoufox.sync_api.Camoufox", _browser_serving(_Page("<html><body></body></html>"))
    )

    result = browse.browse("https://example.com/")

    assert "yielded no readable text" in result.text
