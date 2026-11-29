"""
The NZ law service's routes (research/0008 D3).

    POST /v1/tools/<name>   a tool's arguments -> {text, unit_ids, cost}
    POST /v1/check          {messages} -> {snapshot, checked}
    GET  /v1/case           ?case_id= -> a case's reader page data, or 404
    GET  /v1/provision      ?statute_id=&section= -> a provision's, or 404
    GET  /health            ready once the snapshot is loaded (the startup probe; not
                            /healthz, which Cloud Run's front end keeps for itself)

There is no authentication here: Cloud Run's IAM admits only the apps granted
`run.invoker`. Every /v1 call must name the API version it speaks.
"""

import inspect
import logging
from dataclasses import asdict
from datetime import date

from flask import Flask, abort, jsonify, request
from flask.json.provider import DefaultJSONProvider
from legal_corpus import verify, views
from nz_law.client import API_VERSION, VERSION_HEADER

from nz_law_service.corpus import corpus
from nz_law_service.tools import TOOLS

logger = logging.getLogger(__name__)


class _JSON(DefaultJSONProvider):
    """Dates as ISO strings, as a page prints them, not Flask's HTTP-date default."""

    @staticmethod
    def default(o):
        if isinstance(o, date):
            return o.isoformat()
        return DefaultJSONProvider.default(o)


def create_app() -> Flask:
    """The app, with the snapshot already loaded so the first request does not pay for it."""
    app = Flask(__name__)
    app.json = _JSON(app)
    corpus()

    @app.before_request
    def same_version():
        spoken = request.headers.get(VERSION_HEADER)
        if request.path.startswith("/v1/") and spoken != API_VERSION:
            error = (
                f"This NZ law service speaks API {API_VERSION}; the caller sent {spoken}. "
                "Deploy the service and the app from the same shared-tools commit."
            )
            return jsonify({"error": error}), 409
        return None

    @app.get("/health")
    def health():
        return {"snapshot": corpus().snapshot}

    @app.post("/v1/tools/<name>")
    def tool(name: str):
        run = TOOLS.get(name) or abort(404)
        arguments = request.get_json()
        try:
            inspect.signature(run).bind(**arguments)
        except TypeError as exc:
            return jsonify({"error": f"{name}: {exc}"}), 400
        return asdict(run(**arguments))

    @app.post("/v1/check")
    def check():
        loaded = corpus()
        checked = verify.check_conversation(loaded, request.get_json()["messages"])
        return {
            "snapshot": loaded.snapshot,
            "checked": [None if c is None else [asdict(x) for x in c] for c in checked],
        }

    @app.get("/v1/case")
    def case():
        return views.case_view(corpus(), request.args["case_id"]) or abort(404)

    @app.get("/v1/provision")
    def provision():
        args = request.args
        return views.provision_view(corpus(), args["statute_id"], args["section"]) or abort(404)

    return app
