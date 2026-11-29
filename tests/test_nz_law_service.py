"""
The NZ law service and its client agree (research/0008): the client's calls go
through the real Flask app to a small invented NZ snapshot, so a shape changed on
one side and not the other fails here rather than in an app.
"""

import time

import httpx
import pytest
from legal_core.nz import HIGH_COURT_RULES
from nz_law import client as nz_client
from nz_law.client import NZLaw, VersionMismatch

from nz_law_service import corpus as service_corpus
from nz_law_service.app import create_app
from tests.conftest import NZ_CASE


@pytest.fixture
def service(monkeypatch, nz_corpus):
    """A client whose requests are answered by the service app in this process."""
    monkeypatch.setattr(service_corpus, "_corpus", nz_corpus)
    monkeypatch.setattr(service_corpus, "_loaded_at", time.monotonic())
    app = create_app().test_client()

    def request(method, url, headers, timeout, params=None, json=None):
        response = app.open(
            url.removeprefix("http://nz-law.test"),
            method=method,
            headers=headers,
            query_string=params,
            json=json,
        )
        return httpx.Response(
            response.status_code,
            content=response.data,
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(nz_client.httpx, "request", request)
    monkeypatch.setattr(nz_client, "_identity_token", lambda audience: None)
    return NZLaw("http://nz-law.test/")


def test_a_read_returns_its_text_and_the_units_it_showed(service):
    result = service.tool("nz_read", {"citation": f"{NZ_CASE} at [2]"})
    assert "The example order is refused." in result.text
    assert f"{NZ_CASE}#2" in result.unit_ids
    assert result.cost == 0.0


def test_a_call_that_does_not_fit_a_tool_is_refused_not_run(service):
    with pytest.raises(httpx.HTTPStatusError) as refused:
        service.tool("nz_read", {"citation": NZ_CASE, "pages": [1]})
    assert refused.value.response.status_code == 400
    with pytest.raises(httpx.HTTPStatusError) as unknown:
        service.tool("graph_sql", {"sql": "select 1"})
    assert unknown.value.response.status_code == 404


def test_the_check_uses_each_answers_read_history_and_returns_every_field(service):
    answer = f"Example v Sample {NZ_CASE} at [2]."
    messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": answer, "read_ids": [f"{NZ_CASE}#2"], "id": "m1"},
        {"role": "assistant", "content": answer},
        {"role": "assistant", "content": answer, "stopped": True},
    ]
    snapshot, checked = service.check(messages)
    assert snapshot.startswith("snapshots/")
    assert checked[0] is None and checked[3] is None
    [read], [still_read] = checked[1], checked[2]
    assert read["status"] == "verified" and read["badges"] == []
    # The second answer relies on the first's reading, as a conversation does.
    assert still_read["badges"] == []
    assert answer[read["start"] : read["end"]] == read["text"]
    assert read["covered"] == [2]


def test_reader_pages_come_back_as_data_or_404(service):
    case = service.case(NZ_CASE)
    assert case["case"]["name"] == "Example v Sample"
    assert [u["number"] for u in case["units"]] == [1, 2, 3]
    # A date as the page prints it, not Flask's HTTP-date default.
    assert case["case"]["decision_date"].count("-") == 2
    assert service.case("[2026] NZCA 1") is None
    rule = service.provision(HIGH_COURT_RULES, "8.4")
    assert "Invented current discovery text" in rule["unit"]["text"]
    assert service.provision(HIGH_COURT_RULES, "99.9") is None


def test_a_client_of_another_api_version_is_refused_loudly(service, monkeypatch):
    monkeypatch.setattr(nz_client, "API_VERSION", "0")
    with pytest.raises(VersionMismatch, match="same shared-tools commit"):
        service.tool("nz_read", {"citation": NZ_CASE})
