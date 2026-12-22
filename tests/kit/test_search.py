"""
web_search against the Brave API, and the per-turn cap.

Two things are worth pinning: the exact wire shape (endpoint, key header,
result path), because a wrong one fails silently as "no results" - the failure
mode that killed SearXNG (research/0028) - and the per-turn cap, because it is
the difference between a miss becoming a differently phrased query and becoming
a self-inflicted rate limit.
"""

from chat_kit import config, constants, prompt
from chat_kit.llm.base import ToolCall
from chat_kit.tools import ToolContext, run_tool, search


class _FakeResponse:
    """Enough of httpx.Response for web_search to read."""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _brave_response(*results):
    return {
        "web": {
            "results": [
                {"title": title, "url": url, "description": snippet}
                for title, url, snippet in results
            ]
        }
    }


def _stub_brave(monkeypatch, payload=None, status_code=200):
    captured = {}

    def fake_get(url, *, params, headers, timeout):
        captured.update(url=url, params=params, headers=headers, timeout=timeout)
        return _FakeResponse(payload or _brave_response(), status_code=status_code)

    monkeypatch.setattr(search.httpx, "get", fake_get)
    monkeypatch.setattr(constants, "BRAVE_API_KEY", "test-key")
    return captured


def test_web_search_hits_brave_with_the_key_and_formats_results(monkeypatch):
    captured = _stub_brave(
        monkeypatch,
        _brave_response(
            ("Example", "https://example.com", "An example site."),
            ("Second", "https://second.test", ""),
        ),
    )

    result = search.web_search(
        "example", ToolContext(user_id="u1", username="l", conversation_id="c")
    )

    assert captured["url"] == constants.BRAVE_SEARCH_URL
    assert captured["headers"]["X-Subscription-Token"] == "test-key"
    assert captured["params"]["q"] == "example"
    assert captured["params"]["count"] == search.MAX_RESULTS
    assert "https://example.com" in result
    assert "An example site." in result
    assert "https://second.test" in result


def test_web_search_caps_the_number_of_results(monkeypatch):
    many = [(f"Result {i}", f"https://r{i}.test", "snippet") for i in range(50)]
    _stub_brave(monkeypatch, _brave_response(*many))

    result = search.web_search("q", ToolContext(user_id="u1", username="l", conversation_id="c"))

    assert result.count("https://") == search.MAX_RESULTS


def test_an_empty_query_is_rejected_before_any_request(monkeypatch):
    calls = []
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: calls.append(1) or _FakeResponse({}))
    monkeypatch.setattr(constants, "BRAVE_API_KEY", "test-key")

    result = search.web_search("   ", ToolContext(user_id="u1", username="l", conversation_id="c"))

    assert result.startswith("Error:")
    assert calls == []


def test_a_missing_key_answers_unavailable_without_a_request(monkeypatch):
    calls = []
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: calls.append(1) or _FakeResponse({}))
    monkeypatch.setattr(constants, "BRAVE_API_KEY", "")

    result = search.web_search("q", ToolContext(user_id="u1", username="l", conversation_id="c"))

    assert "no search API key" in result
    assert calls == []


def test_a_rate_limit_or_provider_error_stops_the_turn_searching(monkeypatch):
    for status in (429, 503):
        _stub_brave(monkeypatch, status_code=status)
        result = search.web_search(
            "q", ToolContext(user_id="u1", username="l", conversation_id="c")
        )
        assert f"HTTP {status}" in result
        assert "do not retry" in result


def test_empty_results_stay_a_no_results_answer(monkeypatch):
    _stub_brave(monkeypatch, _brave_response())

    result = search.web_search("q", ToolContext(user_id="u1", username="l", conversation_id="c"))

    assert "No results found" in result
    assert "remaining this turn: 19." in result


# --- The per-turn cap ---


def test_only_web_apps_are_told_about_the_separate_search_limit():
    assert "20 searches per turn" in prompt.preamble([config.WEB])
    assert "20 searches per turn" not in prompt.preamble([])


def test_the_per_turn_budget_runs_out_and_tells_the_model_what_to_do(monkeypatch):
    captured = _stub_brave(monkeypatch, _brave_response(("T", "https://t.test", "D")))
    turn = ToolContext(user_id="u1", username="tester", conversation_id="c")

    for remaining in reversed(range(20)):
        result = search.web_search("example", turn)
        assert f"remaining this turn: {remaining}." in result
        if remaining == 5:
            assert "primary-source" in result
            assert "fetch_url" in result

    assert "https://t.test" in result
    assert len(turn.sources) == 20
    captured.clear()
    rejected = search.web_search("extra", turn)
    assert not captured
    assert turn.charges == [constants.USD_PER_WEB_SEARCH] * 20
    assert turn.searches_remaining == [0]
    for message in (result, rejected):
        assert "Do not call web_search again" in message
        assert "fetch_url" in message
        assert "could not verify" in message

    fresh = ToolContext(user_id="u1", username="tester", conversation_id="c")
    assert "remaining this turn: 19." in search.web_search("example", fresh)


def test_the_cap_reaches_the_model_through_dispatch(monkeypatch):
    """Dispatch is what hands the per-turn counter to web_search at all."""
    _stub_brave(monkeypatch, _brave_response())

    turn = ToolContext(user_id="u1", username="lachlan", conversation_id="c")
    turn.searches_remaining[0] = 0

    result = run_tool(ToolCall(id="call-1", name="web_search", arguments={"query": "x"}), turn)

    assert "budget" in result.content
    assert "call web_search again" in result.content
