"""
Counting what the models install.

The counts decide which libraries get baked into the sandbox image
(research/0024), so the tests that matter are the two that would corrupt that
decision quietly: a library counted under three spellings, and a tool call turned
into a failure by its own bookkeeping.
"""

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from google.api_core import exceptions as google_exceptions

from chat_kit.constants import ADMIN_USERNAME
from chat_kit.data import packages
from chat_kit.data.users import User
from chat_kit.tools import code as code_tools
from chat_kit.tools.context import ToolContext

CONTEXT = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")


@pytest.fixture
def recorded():
    """Every `_record_one` call, with the tally itself stubbed out."""
    calls = []
    with patch.object(
        packages,
        "_record_one",
        side_effect=lambda name, version, direct: calls.append((name, version, direct)),
    ):
        yield calls


def test_one_library_is_one_row_however_it_is_spelled():
    """
    `Flask`, `flask` and `typing_extensions` vs `typing-extensions` are the same
    library. Counting them separately would break the only thing this data is
    for, and Firestore would happily keep three documents.
    """
    assert packages._normalise("Flask") == "flask"
    assert packages._normalise("typing_extensions") == packages._normalise("typing-extensions")
    assert packages._normalise("ruamel.yaml") == "ruamel-yaml"


def test_a_library_named_in_the_command_counts_as_asked_for(recorded):
    packages.record_installs(["scipy==1.14.1"], "uv add scipy")

    assert recorded == [("scipy", "1.14.1", True)]


def test_a_dependency_that_came_along_is_counted_but_not_as_an_ask(recorded):
    """
    The difference between the two counts is the whole point: numpy arriving
    under scipy is worth baking in, but it is not evidence of what models reach
    for.
    """
    packages.record_installs(["numpy==2.3.1", "scipy==1.14.1"], "uv add scipy")

    assert sorted(recorded) == [("numpy", "2.3.1", False), ("scipy", "1.14.1", True)]


def test_the_ask_is_recognised_across_spellings(recorded):
    packages.record_installs(["typing-extensions==4.12.2"], "uv pip install typing_extensions")

    assert recorded == [("typing-extensions", "4.12.2", True)]


def test_one_command_cannot_write_unbounded_documents(recorded):
    """A `uv sync` of a large project resolves hundreds of distributions."""
    packages.record_installs([f"pkg{n}==1.0" for n in range(200)], "uv sync")

    assert len(recorded) == packages.MAX_PER_COMMAND


def test_the_first_sighting_creates_the_row(monkeypatch):
    """
    `update` then create on NotFound, rather than a merge: `first_seen` is only
    true if it is written once.
    """
    document = MagicMock()
    document.update.side_effect = google_exceptions.NotFound("no such document")
    monkeypatch.setattr(packages, "get_db", lambda: _db(document))

    packages._record_one("scipy", "1.14.1", direct=True)

    written = document.set.call_args[0][0]
    assert written["count"] == 1 and written["direct_count"] == 1
    assert isinstance(written["first_seen"], datetime)


def test_a_later_sighting_leaves_first_seen_alone(monkeypatch):
    document = MagicMock()
    monkeypatch.setattr(packages, "get_db", lambda: _db(document))

    packages._record_one("scipy", "1.14.2", direct=False)

    document.set.assert_not_called()
    assert "first_seen" not in document.update.call_args[0][0]


def test_a_firestore_failure_does_not_reach_the_model(monkeypatch):
    """
    This is bookkeeping attached to a tool call the user is already watching
    stream. Losing a count is a nuisance; turning a successful install into a
    failed tool result over one is not.
    """
    document = MagicMock()
    document.update.side_effect = google_exceptions.DeadlineExceeded("firestore is slow today")
    monkeypatch.setattr(packages, "get_db", lambda: _db(document))

    packages._record_one("scipy", "1.14.1", direct=True)


def test_run_command_counts_what_the_sandbox_reported():
    result = {"exit_code": 0, "stdout": "Installed 1 package", "installed": ["scipy==1.14.1"]}

    with (
        patch.object(code_tools, "call", return_value=result),
        patch.object(packages, "record_installs") as record,
    ):
        code_tools.run_command("uv add scipy", CONTEXT)

    record.assert_called_once_with(["scipy==1.14.1"], "uv add scipy")


def test_a_command_that_installed_nothing_writes_nothing():
    with (
        patch.object(code_tools, "call", return_value={"exit_code": 0, "stdout": "hello"}),
        patch.object(packages, "record_installs") as record,
    ):
        code_tools.run_command("echo hello", CONTEXT)

    record.assert_not_called()


def test_a_broken_counter_cannot_fail_the_command():
    """The command already ran. Its output is owed to the model either way."""
    result = {"exit_code": 0, "stdout": "done", "installed": ["scipy==1.14.1"]}

    with (
        patch.object(code_tools, "call", return_value=result),
        patch.object(packages, "record_installs", side_effect=RuntimeError("firestore is down")),
    ):
        assert "done" in code_tools.run_command("uv add scipy", CONTEXT)


def test_a_rebuilt_environment_is_reported_to_the_model():
    """
    A cold landing that had to reinstall explains a delay the model just paid
    for, and pre-empts an ImportError it would otherwise diagnose from scratch.
    """
    result = {"exit_code": 0, "stdout": "", "restored": ["humanize==4.16.0"]}

    with patch.object(code_tools, "call", return_value=result):
        answer = code_tools.run_command("python analyse.py", CONTEXT)

    assert "humanize==4.16.0" in answer and "pyproject.toml" in answer


def test_the_packages_console_is_admin_only(app):
    with patch("flask_login.utils._get_user", return_value=_user("someone-else")):
        assert app.test_client().get("/admin/packages").status_code == 404


def test_the_packages_console_ranks_by_what_was_asked_for(app):
    rows = [
        {"name": "numpy", "count": 40, "direct_count": 2},
        {"name": "scipy", "count": 9, "direct_count": 9},
    ]

    with (
        patch("flask_login.utils._get_user", return_value=_user(ADMIN_USERNAME)),
        patch.object(packages, "list_all", return_value=rows),
    ):
        body = app.test_client().get("/admin/packages").get_data(as_text=True)

    assert body.index("scipy") < body.index("numpy")


def _db(document):
    db = MagicMock()
    db.collection.return_value.document.return_value = document
    return db


def _user(username: str) -> User:
    return User({"id": "u1", "username": username, "password": "x", "usage_cap": 0.0})
