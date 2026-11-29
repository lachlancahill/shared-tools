"""The NZ group's access boundary and its read-history/checker integration."""

import subprocess
import sys
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from legal_core.citations import StatuteNames
from legal_core.resolver import CaseIndex
from legal_corpus import verify
from legal_corpus.profile import NEW_ZEALAND
from nz_law.client import ToolResult

from chat_kit import legal, tool_groups
from chat_kit.data import conversations, projects
from chat_kit.llm.base import TextDelta, ToolCall, Usage
from chat_kit.prompt import build_system_prompt
from chat_kit.tools import TOOLS_BY_NAME, ToolContext, run_tool, tools_for
from chat_kit.tools.nz import nz_read, nz_semantic_search
from chat_kit.tools.skill import check_arguments
from tests.kit.test_live_turn import assistant_writes, make_conversation, make_user, run_turn

CASE = "[2026] NZCA 99999"
UNIT = f"{CASE}#2"
ANSWER = f"Example v Sample {CASE} at [2]."


@pytest.fixture
def nz_law_limited_to_robin():
    """Prove the gate itself: nothing is limited today, but a limit must hold everywhere."""
    limits = {"nz-law": frozenset({"robin"})}
    with patch.object(tool_groups.constants, "TOOL_GROUP_USERS", limits):
        yield


@pytest.mark.usefixtures("nz_law_limited_to_robin")
@pytest.mark.parametrize("name", ["nz_read", "use_skill_tool", "load_skill"])
@pytest.mark.parametrize("username,groups", [("sam", ("nz-law",)), ("robin", ())])
def test_direct_enveloped_and_loaded_calls_cannot_bypass_access(name, username, groups):
    arguments = {"citation": CASE}
    if name == "use_skill_tool":
        arguments = {"name": "nz_read", "arguments": arguments}
    elif name == "load_skill":
        arguments = {"name": "nz-law"}
    context = ToolContext("u1", username, "c1", skills=["nz-law"], tool_groups=groups)
    with patch.object(legal, "service", side_effect=AssertionError("must not call")):
        result = run_tool(ToolCall("1", name, arguments), context)
    assert "New Zealand law" not in result.content
    assert "not available" in result.content or "no skill named" in result.content


def test_normal_chats_do_not_advertise_or_import_the_legal_stack():
    assert "nz-law" not in build_system_prompt("", skills=["nz-law"])
    enabled = build_system_prompt("", skills=["nz-law"], tool_groups=("nz-law",))
    assert "nz_read" in enabled and "8.4A" in enabled
    assert "nz_canon" not in enabled
    assert all(t.skill is None for t in tools_for(True))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import chat_kit.tools; "
            "assert not {'duckdb', 'pyarrow', 'lancedb'} & sys.modules.keys()",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_every_account_may_enable_a_group_nobody_has_limited():
    assert tool_groups.available("sam") == tool_groups.GROUPS
    assert tool_groups.enabled(("nz-law",), "sam") == ("nz-law",)
    assert tool_groups.enabled((), "sam") == ()


def test_limiting_a_group_applies_at_every_check():
    limits = {"nz-law": frozenset({"robin"})}
    with patch.object(tool_groups.constants, "TOOL_GROUP_USERS", limits):
        assert "nz-law" in tool_groups.available("robin")
        assert "nz-law" not in tool_groups.available("sam")
        # A conversation made before the limit loses the group, not just the checkbox.
        assert tool_groups.enabled(("nz-law",), "sam") == ()
        with pytest.raises(ValueError):
            tool_groups.validate(["nz-law"], "sam")


def test_groups_are_validated_and_frozen_when_a_conversation_is_created():
    assert tool_groups.validate(["nz-law"], "robin") == ("nz-law",)
    for value in ("nz-law", ["invented"], [True]):
        with pytest.raises(ValueError):
            tool_groups.validate(value, "robin")
    db = MagicMock()
    with patch.object(conversations, "get_db", return_value=db):
        conversation = conversations.create_conversation(
            "u1", "Law", "", 0.0, "model", project_id="p1", tool_groups=("nz-law",)
        )
    assert conversation.tool_groups == conversation.skills == ("nz-law",)
    stored = db.collection.return_value.document.return_value.set.call_args.args[0]
    assert conversations.Conversation.from_dict(stored).tool_groups == ("nz-law",)
    assert projects.Project.from_dict({"id": "p1", "user_id": "u1"}).tool_groups == ()


def test_numeric_bounds_integer_arrays_and_item_enums_are_checked():
    search = TOOLS_BY_NAME["nz_keyword_search"].parameters
    for values in (
        {"limit": 11},
        {"limit": 0},
        {"since": True},
        {"since": 2020.5},
        {"courts": ["SCC"]},
    ):
        assert check_arguments("nz_keyword_search", search, {"query": "q", **values})
    read = TOOLS_BY_NAME["nz_read"].parameters
    for paragraphs in ([True], [1.5], ["2"], [0]):
        assert check_arguments("nz_read", read, {"citation": CASE, "paragraphs": paragraphs})
    assert not check_arguments("nz_read", read, {"citation": CASE, "paragraphs": [2, 3]})


def test_reader_records_only_returned_units_and_semantic_search_bills_its_cost():
    context = ToolContext("u1", "robin", "c1", tool_groups=("nz-law",))
    service = MagicMock()
    service.tool.return_value = ToolResult("context", [UNIT], 0.0)
    with patch.object(legal, "service", return_value=service):
        assert nz_read(CASE, context) == "context"
    # Only what the model gave is sent; the service applies the defaults.
    service.tool.assert_called_once_with("nz_read", {"citation": CASE})
    assert context.read_ids == {UNIT}
    assert context.charges == []
    service.tool.return_value = ToolResult("results", [], 0.012)
    with patch.object(legal, "service", return_value=service):
        assert nz_semantic_search("disclosure", context, courts=["NZSC"]) == "results"
    assert context.charges == [0.012]


@pytest.fixture
def nz_service():
    """The service, faked: the real shared checker over a corpus of invented text, no network."""
    case = {"name": "Example v Sample", "tier": "A", "unit": "paragraph"}
    unit = {
        "id": UNIT,
        "number": 2,
        "text": "Invented words about disclosure.",
        "segment_authors": None,
        "segment_kind": "dissenting",
    }
    corpus = SimpleNamespace(
        profile=NEW_ZEALAND,
        snapshot="snapshots/invented",
        case_index=CaseIndex.from_pairs([(CASE, CASE)]),
        statute_names=StatuteNames([], built_in=NEW_ZEALAND.statute_names),
        case=lambda _: case,
        sql=lambda *_: [],
        units_by_id=lambda ids: {UNIT: unit} if UNIT in ids else {},
        reasons_kind=lambda _, authors, kind: kind,
    )
    return FakeService(corpus)


class FakeService:
    """The service's check, run on an invented corpus and answered as the service does."""

    def __init__(self, corpus):
        self.corpus = corpus

    def check(self, messages):
        checked = verify.check_conversation(self.corpus, messages)
        return self.corpus.snapshot, [
            None if c is None else [asdict(x) for x in c] for c in checked
        ]

    def tool(self, name, arguments):
        return ToolResult("<script>untrusted</script>", [], 0.0)


def test_citation_end_is_a_javascript_offset_past_an_emoji(nz_service):
    """The browser inserts marks by this offset, and an emoji is two units there."""
    content = f"\N{ROCKET} {ANSWER}"
    with patch.object(legal, "service", return_value=nz_service):
        plain = legal.check_messages("c1", [{"role": "assistant", "content": ANSWER}])[0]
        shifted = legal.check_messages("c1", [{"role": "assistant", "content": content}])[0]
    citation = plain["citations"][0]
    assert ANSWER[: citation["end"]].endswith(citation["text"])
    assert shifted["citations"][0]["end"] == citation["end"] + len("\N{ROCKET} ") + 1


def test_checker_keeps_prior_short_forms_read_history_and_warnings(nz_service):
    messages = [
        {"role": "assistant", "content": ANSWER, "read_ids": [UNIT]},
        {"role": "assistant", "content": "Example at [2]."},
        {"role": "assistant", "content": "Example at [2].", "stopped": True},
    ]
    with patch.object(legal, "service", return_value=nz_service):
        checked = legal.check_messages("c1", messages)
    assert [c["status"] for c in checked] == ["checked", "checked", "unchecked"]
    short = checked[1]["citations"][0]
    assert short["status"] == "verified"
    assert short["badges"] == ["dissent"]
    assert parse_qs(urlsplit(short["link"]).query)["citation"] == [f"{CASE} at [2]"]
    with patch.object(legal, "service", return_value=nz_service):
        unread = legal.check_messages("c1", [{"role": "assistant", "content": ANSWER}])
    assert "not read in context" in unread[0]["citations"][0]["badges"]
    with patch.object(legal, "service", side_effect=OSError("unavailable")):
        failed = legal.check_messages("c1", messages)
    assert all(c["status"] == "failed" for c in failed)


@pytest.mark.parametrize("checkpoints,status", [([], "checked"), ([False], "unchecked")])
def test_live_check_is_stored_and_streamed_before_done(app, nz_service, checkpoints, status):
    conversation = replace(make_conversation(), tool_groups=("nz-law",), skills=("nz-law",))
    history = [{"role": "assistant", "content": ANSWER, "read_ids": [UNIT]}]
    events = MagicMock()
    with (
        patch("tests.kit.test_live_turn.make_conversation", return_value=conversation),
        patch.object(conversations, "get_messages", return_value=history),
        patch.object(legal, "service", return_value=nz_service),
    ):
        body, _, _, _ = run_turn(
            app, [[TextDelta("Example at [2]."), Usage(10, 10)]], checkpoints, events
        )
    (stored,) = assistant_writes(events)
    check = stored.kwargs["segments"][-1]
    assert check["type"] == "citation_check" and check["status"] == status
    if status == "checked":
        assert check["citations"][0]["badges"] == ["dissent"]
    assert body.index(f'"status": "{status}"') < body.index("event: done")


def test_a_checker_failure_keeps_and_bills_the_answer_but_never_marks_it_checked(app):
    conversation = replace(make_conversation(), tool_groups=("nz-law",), skills=("nz-law",))
    events = MagicMock()
    with (
        patch("tests.kit.test_live_turn.make_conversation", return_value=conversation),
        patch.object(conversations, "get_messages", return_value=[]),
        patch.object(legal, "service", side_effect=OSError("offline")),
    ):
        body, _, _, _ = run_turn(app, [[TextDelta(ANSWER), Usage(10, 10)]], [], events)
    (stored,) = assistant_writes(events)
    assert stored.args[2] == ANSWER and stored.kwargs["cost"] > 0
    assert stored.kwargs["segments"][-1]["status"] == "failed"
    assert '"status": "failed"' in body and "event: done" in body


@pytest.mark.usefixtures("nz_law_limited_to_robin")
@pytest.mark.parametrize(
    "username,owned,groups",
    [
        ("robin", False, ("nz-law",)),
        ("sam", True, ("nz-law",)),
        ("robin", True, ()),
    ],
)
def test_source_links_recheck_ownership_and_current_access(app, username, owned, groups):
    user = make_user()
    user.username = username
    conversation = replace(make_conversation(), tool_groups=groups) if owned else None
    with (
        patch("flask_login.utils._get_user", return_value=user),
        patch.object(conversations, "get_conversation", return_value=conversation),
        patch.object(legal, "service", side_effect=AssertionError("must not call")),
    ):
        client = app.test_client()
        response = client.get("/api/conversations/conv-1/law?citation=HCR+r+8.7")
        citations = client.get("/api/conversations/conv-1/citations")
    assert response.status_code == citations.status_code == 404


def test_source_is_plain_text_and_reopening_rechecks_saved_answers(app, nz_service):
    """Opening does not wait for the check, which can load the whole corpus (0063)."""
    conversation = replace(make_conversation(), tool_groups=("nz-law",), skills=("nz-law",))
    messages = [{"id": "m1", "role": "assistant", "content": ANSWER, "read_ids": [UNIT]}]
    with (
        patch("flask_login.utils._get_user", return_value=make_user()),
        patch.object(conversations, "get_conversation", return_value=conversation),
        patch.object(conversations, "get_messages", return_value=messages),
        patch("chat_kit.routes.chat.live.get", return_value=None),
        patch.object(legal, "service", return_value=nz_service),
    ):
        client = app.test_client()
        source = client.get("/api/conversations/conv-1/law?citation=HCR+r+8.7")
        checked = client.get("/api/conversations/conv-1/citations")
        with patch.object(legal, "service", side_effect=AssertionError("must not call")):
            opened = client.get("/api/conversations/conv-1")
    assert source.mimetype == "text/plain"
    assert source.headers["X-Content-Type-Options"] == "nosniff"
    assert opened.json["checks_citations"]
    assert opened.json["messages"][0]["segments"][-1]["status"] == "checking"
    check = checked.json["checks"]["m1"]
    assert check["status"] == "checked" and check["citations"][0]["badges"] == ["dissent"]
