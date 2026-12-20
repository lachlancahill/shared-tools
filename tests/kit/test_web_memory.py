"""
The per-turn memory behind fetch_url and browse.

Two behaviours, and one non-behaviour that matters more than either: a refused
host is remembered *per tool*, so a host that blocks plain HTTP clients does not
also lock out the browser. That case is not hypothetical - it is measured, in
research/debug/2026-08-23, where eBay answered fetch_url with HTTP 418 twice and
then rendered 2,181 characters of real results to browse.
"""

import importlib

import pytest

import chat_kit.tools.fetch as fetch_tool
from chat_kit.tools import ToolContext
from chat_kit.tools.web_memory import WebMemory

# `chat_kit.tools` re-exports the `browse` *function*, which shadows the
# submodule of the same name on the package - so the module has to be asked for
# by name rather than reached through the attribute.
browse_tool = importlib.import_module("chat_kit.tools.browse")


def _context() -> ToolContext:
    return ToolContext(user_id="u", username="u", conversation_id="c")


class _Service:
    """Stands in for the tools service, counting the calls that reach it."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, endpoint, payload, *, timeout):
        self.calls.append(payload["url"])
        return self.replies.pop(0) if self.replies else {"result": "ok", "status": 200}


def test_the_same_url_is_not_fetched_twice_in_one_turn(monkeypatch):
    service = _Service({"result": "Fetched x - extracted 10 characters.\n\nbody", "status": 200})
    monkeypatch.setattr(fetch_tool, "call", service)
    context = _context()

    first = fetch_tool.fetch_url("https://example.com/a", context)
    second = fetch_tool.fetch_url("https://example.com/a", context)

    assert service.calls == ["https://example.com/a"]
    assert "already called fetch_url on this exact URL" in second
    # The note comes back so the model knows what it got; the body does not,
    # because the body is already in its context from the first call.
    assert first.startswith("Fetched x")
    assert "body" not in second


def test_a_refused_host_is_not_fetched_again_this_turn(monkeypatch):
    service = _Service(
        {"result": "Error: https://blocked.test/a returned HTTP 403 (Forbidden).", "status": 403}
    )
    monkeypatch.setattr(fetch_tool, "call", service)
    context = _context()

    first = fetch_tool.fetch_url("https://blocked.test/a", context)
    other_path = fetch_tool.fetch_url("https://blocked.test/b", context)

    assert service.calls == ["https://blocked.test/a"]
    assert "Some sites block cloud servers; try another source." in first
    assert not context.sources
    assert "refusing an earlier fetch_url call" in other_path
    assert "Try browse" in other_path


def test_a_host_that_refuses_fetch_does_not_block_browse(monkeypatch):
    """The eBay case: 418 to the HTTP client, real results to the browser."""
    fetch_service = _Service(
        {"result": "Error: https://shop.test/x returned HTTP 418 (I'm a teapot).", "status": 418}
    )
    browse_service = _Service({"result": "Rendered ... 29 results", "status": 200})
    monkeypatch.setattr(fetch_tool, "call", fetch_service)
    monkeypatch.setattr(browse_tool, "call", browse_service)
    context = _context()

    fetch_tool.fetch_url("https://shop.test/x", context)
    rendered = browse_tool.browse("https://shop.test/x", context)

    assert browse_service.calls == ["https://shop.test/x"]
    assert "29 results" in rendered


def test_a_missing_status_remembers_nothing(monkeypatch):
    """
    A tools service older than this change sends no status.

    Nothing is then remembered as a refusal, which is the safe direction for a
    deploy that lands one service before the other: the model wastes a call, it
    does not lose a site.
    """
    service = _Service(
        {"result": "Error: https://old.test/a returned HTTP 403 (Forbidden)."},
        {"result": "Error: https://old.test/b returned HTTP 403 (Forbidden)."},
    )
    monkeypatch.setattr(fetch_tool, "call", service)
    context = _context()

    fetch_tool.fetch_url("https://old.test/a", context)
    fetch_tool.fetch_url("https://old.test/b", context)

    assert len(service.calls) == 2


def test_only_statuses_aimed_at_us_are_remembered():
    """A 404 or a 500 says nothing about the host's policy toward us."""
    memory = WebMemory()
    memory.record("fetch_url", "https://a.test/x", "Error: ... 404.", 404)
    memory.record("fetch_url", "https://b.test/x", "Error: ... 503.", 503)
    memory.record("fetch_url", "https://c.test/x", "Error: ... 429.", 429)

    assert memory.recall("fetch_url", "https://a.test/y") is None
    assert memory.recall("fetch_url", "https://b.test/y") is None
    assert memory.recall("fetch_url", "https://c.test/y") is not None


def test_the_memory_does_not_outlive_the_turn(monkeypatch):
    service = _Service(
        {"result": "Error: ... 403.", "status": 403}, {"result": "Error: ... 403.", "status": 403}
    )
    monkeypatch.setattr(fetch_tool, "call", service)

    fetch_tool.fetch_url("https://blocked.test/a", _context())
    fetch_tool.fetch_url("https://blocked.test/a", _context())

    assert len(service.calls) == 2


@pytest.mark.parametrize(
    ("groups", "said"),
    [((), 'turning on "New Zealand law"'), (("nz-law",), "`nz_read`")],
)
def test_a_blocked_nz_law_site_points_to_the_held_text(monkeypatch, groups, said):
    """Its bot check is a 202, which reads as no refusal, so the app must know the site."""
    service = _Service()
    monkeypatch.setattr(fetch_tool, "call", service)
    monkeypatch.setattr(browse_tool, "call", service)
    context = ToolContext(user_id="u", username="u", conversation_id="c", tool_groups=groups)

    for tool in (fetch_tool.fetch_url, browse_tool.browse):
        assert said in tool("https://www.legislation.govt.nz/act/public/1991/0069", context)
    assert not service.calls
    fetch_tool.fetch_url("https://notlegislation.govt.nz/", context)
    assert service.calls == ["https://notlegislation.govt.nz/"]
