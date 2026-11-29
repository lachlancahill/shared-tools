"""The host owns its pages; its APIs and assets don't acquire chat's policies."""

from dataclasses import replace

from flask import Flask

from chat_kit.app import init_app
from tests.kit.conftest import TEST_CONFIG


def test_existing_flask_app_keeps_its_pages_beside_the_kit():
    host = Flask(__name__, static_folder=None)

    @host.post("/domain/api")
    def domain_api():
        return "host"

    init_app(host, replace(TEST_CONFIG, chat_path="/ask"))
    client = host.test_client()
    assert client.post("/domain/api").data == b"host"
    assert client.post("/api/chat").json["csrf"] is True
    assert client.get("/ask").status_code == 302
    assert client.get("/login").status_code == 200
    assert client.get("/static/core.css").mimetype == "text/css"
