"""
`view_image`: a vision model looks at a workspace picture (research/0074, R7).

OCR loses what is highlighted, handwritten or laid out; this hands the model the picture.
Pinned: the picture comes back as an image on the result, the workspace boundary holds,
and a model that cannot see is told so rather than sent a picture its provider rejects.
"""

import io
from unittest.mock import patch

from PIL import Image

from chat_kit.llm.base import ToolCall
from chat_kit.tools import TOOLS_BY_NAME, ToolContext, run_tool
from chat_kit.tools.skill import check_schema
from chat_kit.tools.view_image import view_image


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "yellow").save(buffer, "PNG")
    return buffer.getvalue()


class _Blob:
    def __init__(self, data: bytes):
        self.data, self.size = data, len(data)

    def download_as_bytes(self):
        return self.data


def _context(images_visible: bool = True) -> ToolContext:
    return ToolContext(
        user_id="u1",
        username="sam",
        conversation_id="c1",
        workspace_id="project-p1",
        images_visible=images_visible,
    )


def test_a_workspace_image_comes_back_as_a_picture_on_the_result():
    context = _context()
    with patch("chat_kit.tools.view_image.workspace_files.get", return_value=_Blob(_png())) as get:
        result = run_tool(
            ToolCall(id="c", name="view_image", arguments={"path": "uploads/hoover.png"}), context
        )

    get.assert_called_once_with("project-p1", "uploads/hoover.png")
    (image,) = result.images
    assert image.media_type == "image/png"
    assert "`uploads/hoover.png` (40x30) is attached" in result.content


def test_a_missing_path_or_one_outside_the_workspace_says_there_is_no_image():
    def outside(workspace_id, path):
        raise ValueError("outside the workspace")

    for found in (lambda *_: None, outside):
        context = _context()
        with patch("chat_kit.tools.view_image.workspace_files.get", side_effect=found):
            reply = view_image("../other/secret.png", context)
        assert reply.startswith("There is no image at")
        assert not context.returned_images


def test_a_file_that_is_not_an_image_says_so():
    context = _context()
    with patch("chat_kit.tools.view_image.workspace_files.get", return_value=_Blob(b"%PDF-1.7")):
        reply = view_image("docs/a.pdf", context)

    assert "not an image this tool can open" in reply
    assert not context.returned_images


def test_a_model_that_cannot_see_is_told_and_nothing_is_read():
    with patch("chat_kit.tools.view_image.workspace_files.get") as get:
        reply = view_image("uploads/a.png", _context(images_visible=False))

    assert "cannot see images" in reply and "read_photo" in reply
    assert not get.called


def test_the_schema_is_one_the_validator_understands():
    check_schema(TOOLS_BY_NAME["view_image"].parameters)
