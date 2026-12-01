"""
The code execution tools, and the toggle that decides whether they are sent.

The two things worth pinning are the ones that fail quietly. The toggle is a
*prompt-cache* mechanism as much as a feature flag - the tool list is serialised
ahead of the system prompt, so a list that varies within a conversation throws
away the cache and nothing surfaces that except a larger bill (research/0019).
And an unreachable sandbox has to reach the model as a readable outcome, because
the alternative is a turn that dies on a tool call the user is already watching.

See research/0023.
"""

from unittest.mock import patch

from chat_kit.llm.base import ToolCall
from chat_kit.sandbox import SandboxUnavailable
from chat_kit.tools import CODE_TOOLS, TOOLS_BY_NAME, ToolContext, run_tool, tools_for
from chat_kit.tools import code as code_tools

CONTEXT = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")


# --- The toggle ---


def test_the_toggle_has_exactly_two_fixed_shapes():
    """
    Each variant must be byte-identical across every conversation that uses it,
    or the prompt cache is per-conversation and worth nothing. Two constants
    satisfy that; anything assembled per request would not.
    """
    assert tools_for(False) is tools_for(False)
    # Twice, because a function returning a freshly built tuple would still pass
    # an equality check while defeating the cache it exists to protect.
    assert tools_for(True) is tools_for(True)
    assert tools_for(True) == tools_for(False) + CODE_TOOLS
    # And neither carries a tool a skill defers (research/0039): those are in
    # TOOLS for dispatch and in no list that is sent.
    assert all(t.skill is None for t in tools_for(True))


def test_code_tools_are_appended_not_interleaved():
    """
    The base list keeps its exact order and position. A conversation without the
    code environment must serialise identically to how it did before the feature
    existed, or every existing conversation pays a cache write once.
    """
    base = [t.name for t in tools_for(False)]
    assert [t.name for t in tools_for(True)][: len(base)] == base
    assert [t.name for t in CODE_TOOLS] == [
        "run_command",
        "write_file",
        "read_file",
        "list_files",
        "share_file",
        "edit_file",
        "view_image",
    ]


def test_code_tools_dispatch_even_when_not_sent():
    """
    A model can call a tool it saw earlier in a conversation whose toggle has
    since been turned off. That should reach the real tool and get a real answer,
    not an "unknown tool" error that sends it round again.
    """
    for tool in CODE_TOOLS:
        assert tool.name in TOOLS_BY_NAME


# --- Results the model has to be able to act on ---


def test_an_unreachable_sandbox_becomes_a_readable_result():
    with patch.object(
        code_tools, "call", side_effect=SandboxUnavailable("the service did not respond")
    ):
        result = run_tool(
            ToolCall(id="c", name="run_command", arguments={"command": "ls"}), CONTEXT
        )

    assert "unavailable" in result.content
    # Telling it not to retry matters: without that it burns the turn's tool
    # budget on a service that is not coming back.
    assert "Do not retry" in result.content


def test_a_refused_path_comes_back_as_an_error_not_an_exception():
    """
    The service answers 400 for a path outside the workspace. That is a mistake
    the model can correct on the next call, so it must arrive as text.
    """
    with patch.object(code_tools, "call", return_value={"error": "Path '/etc/passwd' is outside"}):
        result = run_tool(
            ToolCall(id="c", name="read_file", arguments={"path": "/etc/passwd"}), CONTEXT
        )

    assert result.content.startswith("Error:")
    assert "outside" in result.content


def test_a_timeout_says_what_survived():
    """
    Work already written to disk is kept, and the model needs to know that or it
    redoes everything after any timeout.
    """
    with patch.object(code_tools, "call", return_value={"timed_out": True}):
        result = code_tools.run_command("sleep 999", CONTEXT, timeout=30)

    assert "30 seconds" in result
    assert "written to disk is kept" in result


def test_a_nonzero_exit_is_reported_rather_than_hidden():
    with patch.object(
        code_tools,
        "call",
        return_value={"exit_code": 1, "stdout": "", "stderr": "boom", "timed_out": False},
    ):
        result = code_tools.run_command("false", CONTEXT)

    assert "exit code 1" in result
    assert "boom" in result


def test_a_silent_command_says_so():
    """An empty result is ambiguous; "no output" is not."""
    with patch.object(
        code_tools,
        "call",
        return_value={"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False},
    ):
        result = code_tools.run_command("true", CONTEXT)

    assert "no output" in result


def test_the_command_timeout_is_capped():
    """A model asking for an hour must not get one - the turn has its own budget."""
    captured = {}

    def fake_call(endpoint, payload, *, timeout, workspace_id=None):
        captured.update(payload)
        return {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False}

    with patch.object(code_tools, "call", side_effect=fake_call):
        code_tools.run_command("sleep 1", CONTEXT, timeout=10_000)

    from chat_kit import constants

    assert captured["timeout"] == constants.SANDBOX_MAX_TIMEOUT_SECONDS


def test_read_file_reports_which_part_of_the_file_it_returned():
    """
    Offset and limit are what keep a large file out of the context, and a window
    the model cannot locate is worse than no window.
    """
    with patch.object(
        code_tools,
        "call",
        return_value={
            "content": "line",
            "total_lines": 9000,
            "returned_lines": 500,
            "offset": 1000,
            "truncated": True,
        },
    ):
        result = code_tools.read_file("big.csv", CONTEXT, offset=1000, limit=500)

    assert "1000-1500 of 9000" in result


def test_an_unconfigured_service_reaches_the_model_as_an_explanation(monkeypatch):
    """
    With no SANDBOX_BASE_URL the tools stay registered and dispatchable, so a
    conversation whose toggle is on gets a sentence it can relay rather than an
    unknown-tool error that looks like the model hallucinating.
    """
    from chat_kit import constants

    monkeypatch.setattr(constants, "SANDBOX_BASE_URL", "")

    result = run_tool(ToolCall(id="c", name="list_files", arguments={}), CONTEXT)

    assert "unavailable" in result.content
    assert not result.content.startswith("Error: no tool named")


# --- Keeping a warm instance honest about the workspace ---


def test_the_first_code_call_of_a_turn_refreshes_the_workspace():
    """
    The app now stages the user's uploaded files straight into the bucket, so the
    sandbox is no longer the only writer. A warm instance never re-reads GCS on
    its own, and its next push mirrors deletions - so without this the upload
    would be invisible and then deleted. Once per turn, because everything after
    the first call is the instance's own work. See research/0026.
    """
    payloads = []

    def fake_call(endpoint, payload, *, timeout, workspace_id=None):
        payloads.append(payload)
        return {
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "timed_out": False,
            "entries": [],
            "content": "",
            "total_lines": 0,
            "returned_lines": 0,
            "offset": 0,
        }

    turn = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")
    with patch.object(code_tools, "call", side_effect=fake_call):
        code_tools.run_command("ls", turn)
        code_tools.list_files(turn)
        code_tools.read_file("out.txt", turn)

    assert [p["refresh"] for p in payloads] == [True, False, False]


def test_each_turn_gets_its_own_refresh():
    """The token is per ToolContext, and a ToolContext is built once per request."""
    first = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")
    second = ToolContext(user_id="u1", username="lachlan", conversation_id="c1")
    first.refresh.pop()

    assert second.refresh == [True]


# --- Workspace credentials (research/0052) ---
#
# The sandbox's service account holds no role on the bucket, so the token a call
# carries is the whole of what that call can touch. Its scope is the security
# boundary between one user's files and another's.


def test_a_workspace_token_is_scoped_to_that_workspace_alone(monkeypatch):
    from chat_kit import constants, sandbox

    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "the-bucket")
    rule = sandbox._access_boundary("project-abc").rules[0]
    expression = rule.availability_condition.expression

    assert rule.available_resource == "//storage.googleapis.com/projects/_/buckets/the-bucket"
    assert "objects/workspaces/project-abc/'" in expression
    assert "objectListPrefix', '').startsWith('workspaces/project-abc/')" in expression
    # A sibling sharing a prefix ("project-abcdef") must not match: the trailing
    # slash in both conditions is what stops it.
    assert "project-abc'" not in expression


def test_only_workspace_calls_carry_a_token(monkeypatch):
    from chat_kit import constants, sandbox

    monkeypatch.setattr(constants, "SANDBOX_BASE_URL", "http://sandbox.test")
    monkeypatch.setattr(constants, "WEB_TOOLS_BASE_URL", "http://web-tools.test")
    monkeypatch.setattr(constants, "WORKSPACE_BUCKET", "the-bucket")
    monkeypatch.setattr(sandbox, "_identity_token", lambda audience: f"token-for-{audience}")
    monkeypatch.setattr(
        sandbox, "workspace_token", lambda workspace_id: f"token-for-{workspace_id}"
    )
    sent = []

    class Response:
        status_code = 200

        def json(self):
            return {}

    def post(url, json, headers, timeout):
        sent.append((url, json, headers))
        return Response()

    monkeypatch.setattr(sandbox.httpx, "post", post)

    sandbox.call("run", {"command": "ls"}, timeout=5, workspace_id="project-abc")
    sandbox.call("fetch", {"url": "https://example.com"}, timeout=5)

    (run_url, run_body, run_headers), (fetch_url, fetch_body, fetch_headers) = sent
    assert run_url == "http://sandbox.test/run"
    assert fetch_url == "http://web-tools.test/fetch"
    assert fetch_headers["Authorization"] == "Bearer token-for-http://web-tools.test"
    assert run_headers[sandbox.TOKEN_HEADER] == "token-for-project-abc"
    assert run_body["workspace_id"] == "project-abc"
    assert sandbox.TOKEN_HEADER not in fetch_headers
    assert "workspace_id" not in fetch_body


def test_a_conversation_outside_a_project_is_its_own_workspace():
    assert CONTEXT.workspace_id == "c1"
    in_project = ToolContext(
        user_id="u1", username="lachlan", conversation_id="c1", workspace_id="project-p1"
    )
    assert in_project.workspace_id == "project-p1"


# --- Editing in place (research/0060) ---


def test_an_edit_sends_only_the_change():
    with patch.object(code_tools, "call", return_value={"bytes_written": 1234}) as call:
        result = run_tool(
            ToolCall(
                id="c",
                name="edit_file",
                arguments={
                    "path": "dashboards/s.html",
                    "old_string": "max=10",
                    "new_string": "max=20",
                },
            ),
            CONTEXT,
        )

    endpoint, payload = call.call_args.args
    assert endpoint == "edit"
    assert (payload["path"], payload["old_string"], payload["new_string"]) == (
        "dashboards/s.html",
        "max=10",
        "max=20",
    )
    assert result.content == "Edited dashboards/s.html; it is now 1,234 bytes."


def test_an_edit_the_service_refused_reaches_the_model_as_text():
    """Text not found, or found twice: both are the model's to fix on the next call."""
    with patch.object(code_tools, "call", return_value={"error": "appears 2 times"}):
        result = code_tools.edit_file("a.py", "x", "y", CONTEXT)

    assert result == "Error: appears 2 times"
