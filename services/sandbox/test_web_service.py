"""A cross-project web caller cannot reach the workspace or code endpoints."""

import app


def test_web_deployment_exposes_only_page_tools_and_health(monkeypatch):
    monkeypatch.setattr(app, "WEB_ONLY", True)
    client = app.app.test_client()
    assert client.get("/health").status_code == 200
    for path in ("/fetch", "/browse"):
        assert client.post(path, json={}).status_code == 400  # reached the URL validator
    for path in ("/run", "/read", "/write", "/list", "/render"):
        assert client.post(path, json={}).status_code == 404
