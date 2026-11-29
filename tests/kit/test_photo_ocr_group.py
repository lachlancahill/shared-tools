"""The photo-ocr tool group (research/0065), and what it proved NZ law had assumed."""

import io
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from PIL import Image

from chat_kit import constants, legal, tool_groups
from chat_kit.data import conversations, projects
from chat_kit.llm.base import TextDelta, ToolCall, Usage
from chat_kit.prompt import build_system_prompt
from chat_kit.skills import index
from chat_kit.tools import ToolContext, photo, run_tool, tools_for
from tests.kit.test_live_turn import assistant_writes, make_conversation, run_turn
from tests.kit.test_projects import signed_in  # noqa: F401 - a fixture

STORED = "a" * 32 + ".jpg"
PACKAGE = constants.PACKAGE_DIR


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(out, "JPEG")
    return out.getvalue()


def _blob(data: bytes) -> SimpleNamespace:
    return SimpleNamespace(size=len(data), download_as_bytes=lambda: data)


@pytest.fixture
def provider(monkeypatch):
    """The real shared reader with only its network call replaced; records each request."""
    from photo_ocr import reader

    sent = []

    def post(url, headers, json, timeout):
        sent.append(json)
        body = {
            "choices": [{"message": {"content": "Printed words"}, "finish_reason": "stop"}],
            "usage": {"estimated_cost": 0.0007},
        }
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(reader.httpx, "post", post)
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "deepinfra", "the-key")
    return sent


def _context(**fields) -> ToolContext:
    fields = {"skills": ["photo-ocr"], "tool_groups": ("photo-ocr",), **fields}
    return ToolContext("u1", "sam", "c1", workspace_id="project-p1", **fields)


def _call(image: str, context: ToolContext) -> str:
    return run_tool(ToolCall("1", "read_photo", {"image": image}), context).content


# --- Access ---


def test_every_account_may_enable_it_and_nothing_turns_it_on():
    assert "photo-ocr" in tool_groups.available("sam")
    assert tool_groups.enabled((), "sam") == ()


@pytest.mark.parametrize("name", ["read_photo", "use_skill_tool", "load_skill"])
def test_the_gate_covers_this_group_as_well_as_nz_law(name, provider):
    arguments = {"image": STORED}
    if name == "use_skill_tool":
        arguments = {"name": "read_photo", "arguments": arguments}
    elif name == "load_skill":
        arguments = {"name": "photo-ocr"}
    limits = {"photo-ocr": frozenset({"robin"})}
    context = _context()
    with patch.object(tool_groups.constants, "TOOL_GROUP_USERS", limits):
        result = run_tool(ToolCall("1", name, arguments), context)
    assert "not available" in result.content or "no skill named" in result.content
    assert not provider and not context.charges


def test_a_conversation_without_the_group_cannot_call_it(provider):
    context = _context(tool_groups=(), skills=[])
    assert "not available" in _call(STORED, context)
    assert not provider


def test_the_skill_is_offered_only_where_the_group_is_on_and_its_tool_is_never_sent():
    assert "photo-ocr" not in index()
    assert "photo-ocr" not in build_system_prompt("", skills=["photo-ocr"])
    assert "plausible wrong word" in build_system_prompt(
        "", skills=["photo-ocr"], tool_groups=("photo-ocr",)
    )
    for code_enabled in (False, True):
        assert "read_photo" not in {t.name for t in tools_for(code_enabled)}


def test_a_limit_added_later_drops_only_that_groups_skill():
    skills = ["photo-ocr", "nz-law", "feedback"]
    assert tool_groups.permitted_skills(skills, ("nz-law",)) == ["nz-law", "feedback"]


def test_an_ordinary_process_does_not_load_the_reader_or_classifier():
    code = (
        "import sys; import chat_kit.tools; "
        "assert not {'photo_ocr.reader', 'onnxruntime'} & sys.modules.keys()"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


# --- Reading ---


def test_a_stored_image_is_read_from_this_conversation_and_charged(provider):
    context = _context()
    with patch("chat_kit.tools.photo.image_store.get", return_value=_blob(_jpeg())) as get:
        result = _call(STORED, context)
    get.assert_called_once_with("c1", STORED)
    assert "<photo_text>\nPrinted words\n</photo_text>" in result
    assert "plausible but wrong" in result
    assert context.charges == [0.0007]
    assert context.photo_reads_remaining == [constants.MAX_PHOTO_READS_PER_TURN - 1]


def test_a_project_upload_is_read_from_this_workspace(provider):
    context = _context()
    with patch("chat_kit.tools.photo.workspace_files.get", return_value=_blob(_jpeg())) as get:
        assert "Printed words" in _call("uploads/page.jpg", context)
    get.assert_called_once_with("project-p1", "uploads/page.jpg")


@pytest.mark.parametrize("found", [None, ValueError("outside")])
def test_a_missing_or_refused_path_answers_the_same_and_costs_nothing(provider, found):
    context = _context()
    with patch("chat_kit.tools.photo.workspace_files.get", side_effect=[found]):
        assert "no image named" in _call("../other/page.jpg", context)
    assert not provider and not context.charges
    assert context.photo_reads_remaining == [constants.MAX_PHOTO_READS_PER_TURN]


def test_a_workspace_file_over_the_upload_limit_is_refused_before_download(provider):
    blob = SimpleNamespace(
        size=constants.MAX_ATTACHMENT_BYTES + 1,
        download_as_bytes=MagicMock(side_effect=AssertionError("must not download")),
    )
    with patch("chat_kit.tools.photo.workspace_files.get", return_value=blob):
        assert "too large" in _call("outputs/huge.jpg", _context())
    assert not provider


def test_a_file_that_is_not_an_image_is_explained_and_not_charged(provider):
    context = _context()
    with patch("chat_kit.tools.photo.workspace_files.get", return_value=_blob(b"not an image")):
        assert "could not be read" in _call("uploads/notes.txt", context)
    assert not provider and not context.charges


def test_the_cap_stops_paid_calls_and_says_what_to_do_instead(provider):
    context = _context()
    context.photo_reads_remaining[0] = 1
    with patch("chat_kit.tools.photo.image_store.get", return_value=_blob(_jpeg())):
        assert "Printed words" in _call(STORED, context)
        refused = _call(STORED, context)
    assert "Do not call read_photo again" in refused
    assert len(provider) == 1 and context.charges == [0.0007]


def test_a_failed_call_uses_the_cap_and_is_not_charged(monkeypatch):
    from photo_ocr import reader

    def fails(url, headers, json, timeout):
        return httpx.Response(500, request=httpx.Request("POST", url))

    monkeypatch.setattr(reader.httpx, "post", fails)
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "deepinfra", "the-key")
    context = _context()
    with patch("chat_kit.tools.photo.image_store.get", return_value=_blob(_jpeg())):
        assert "Error" in _call(STORED, context)
    assert not context.charges
    assert context.photo_reads_remaining == [constants.MAX_PHOTO_READS_PER_TURN - 1]


def test_no_provider_key_says_so_rather_than_failing_a_call(monkeypatch):
    monkeypatch.setitem(constants.PROVIDER_API_KEYS, "deepinfra", "")
    assert "unavailable" in photo.read_photo(STORED, _context())


# --- Citation checks belong to NZ law, not to having any group ---


def test_a_photo_only_turn_starts_no_citation_check_and_calls_no_nz_service(app):
    conversation = replace(make_conversation(), tool_groups=("photo-ocr",), skills=("photo-ocr",))
    events = MagicMock()
    with (
        patch("tests.kit.test_live_turn.make_conversation", return_value=conversation),
        patch.object(legal, "service", side_effect=AssertionError("must not call")),
        patch.object(legal, "check_messages", side_effect=AssertionError("must not check")),
    ):
        body, _, _, _ = run_turn(app, [[TextDelta("It says hello."), Usage(10, 10)]], [], events)
    assert "citation_check" not in body
    (stored,) = assistant_writes(events)
    assert all(s["type"] != "citation_check" for s in stored.kwargs["segments"])


def test_both_groups_together_still_check_citations(app):
    groups = ("nz-law", "photo-ocr")
    conversation = replace(make_conversation(), tool_groups=groups, skills=groups)
    checked = [{"type": "citation_check", "status": "checked", "citations": []}]
    with (
        patch("tests.kit.test_live_turn.make_conversation", return_value=conversation),
        patch.object(conversations, "get_messages", return_value=[]),
        patch.object(legal, "check_messages", return_value=checked) as check,
    ):
        body, _, _, _ = run_turn(app, [[TextDelta("Example."), Usage(10, 10)]], [], MagicMock())
    assert check.called and "citation_check" in body


def test_reopening_a_photo_only_conversation_does_not_load_the_corpus(signed_in):  # noqa: F811
    conversation = replace(make_conversation(), tool_groups=("photo-ocr",), skills=("photo-ocr",))
    with (
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=conversation),
        patch("chat_kit.routes.chat.conversations.get_messages", return_value=[]),
        patch("chat_kit.routes.chat.live.get", return_value=None),
        patch.object(legal, "check_messages", side_effect=AssertionError("must not check")),
    ):
        assert signed_in.get("/api/conversations/conv-1").status_code == 200


# --- The project page ---


def test_the_page_offers_each_group_and_shows_which_are_on(signed_in):  # noqa: F811
    project = projects.Project(id="p1", user_id="u1", name="P", tool_groups=("photo-ocr",))
    with patch("chat_kit.routes.projects.projects.get_project", return_value=project):
        body = signed_in.get("/projects/p1").get_data(as_text=True)
    assert 'data-tool-group="nz-law" >' in body
    assert 'data-tool-group="photo-ocr" checked' in body
    assert "DeepInfra" in body


def test_saving_keeps_both_groups(signed_in):  # noqa: F811
    with patch("chat_kit.routes.projects.projects.update_project") as update:
        update.return_value = projects.Project(id="p1", user_id="u1", name="P")
        response = signed_in.patch(
            "/api/projects/p1", json={"tool_groups": ["photo-ocr", "nz-law"]}
        )
    assert response.status_code == 200
    assert update.call_args.kwargs["tool_groups"] == ("nz-law", "photo-ocr")


def test_the_page_script_saves_every_ticked_group_not_one_named_box():
    script = (PACKAGE / "static/js/project.js").read_text()
    assert "[data-tool-group]:checked" in script
    assert "nz-law" not in script
