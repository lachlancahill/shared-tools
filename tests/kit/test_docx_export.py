"""
Answers as Word documents, and Word documents as text (research/0074, R3).

The exporter is what lets a model write a draft in its reply instead of inside a
python-docx script, so what is pinned is that the parts of an answer survive into
a document Word (here, python-docx) reads back. The routes are pinned the way
every route here is: ownership before anything, 404 for anything refused.
"""

import io
from unittest.mock import patch

from docx import Document

from chat_kit import attachments, docx_export
from chat_kit.data.conversations import Conversation
from chat_kit.data.users import User

ANSWER = """# Defence opening

Members of the jury, **this case** turns on *one* question.

## What you will hear

- The first witness
- The second witness
  - who was across the street

1. Identification
2. Timing

> Proof beyond reasonable doubt.

| Witness | Called by |
|---|---|
| Mrs Wilson | **Crown** |
| Ms Hoover | Defence |
"""

CONVERSATION_ID = "conv-1"
OWNED = Conversation(
    id=CONVERSATION_ID,
    user_id="u1",
    name="Opening: draft 2",
    system_prompt="",
    temperature=0.0,
    model_id="m",
)


def _read_back(markdown: str):
    return Document(io.BytesIO(docx_export.to_docx(markdown)))


def test_headings_lists_bold_and_a_table_survive_into_word():
    document = _read_back(ANSWER)
    paragraphs = [(p.style.name, p.text) for p in document.paragraphs]

    assert ("Heading 1", "Defence opening") in paragraphs
    assert ("Heading 2", "What you will hear") in paragraphs
    assert ("List Bullet", "The first witness") in paragraphs
    assert ("List Bullet 2", "who was across the street") in paragraphs
    assert ("Normal", "1.\tIdentification") in paragraphs
    assert ("Quote", "Proof beyond reasonable doubt.") in paragraphs

    body = next(p for p in document.paragraphs if p.text.startswith("Members"))
    assert [r.text for r in body.runs if r.bold] == ["this case"]
    assert [r.text for r in body.runs if r.italic] == ["one"]
    assert "**" not in body.text

    (table,) = document.tables
    assert [[c.text for c in row.cells] for row in table.rows] == [
        ["Witness", "Called by"],
        ["Mrs Wilson", "Crown"],
        ["Ms Hoover", "Defence"],
    ]
    assert all(run.bold for run in table.rows[0].cells[0].paragraphs[0].runs)


def test_a_document_reads_back_as_markdown_in_order():
    text = docx_export.to_text(docx_export.to_docx(ANSWER))

    assert text.startswith("# Defence opening")
    assert "**this case**" in text and "*one*" in text
    assert "- The first witness\n- The second witness" in text
    assert "| Mrs Wilson | Crown |" in text
    assert text.index("## What you will hear") < text.index("| Witness | Called by |")


def test_a_word_attachment_is_read_as_a_document():
    result = attachments.extract("speech.docx", docx_export.to_docx(ANSWER))

    assert "# Defence opening" in result.text
    assert "Word document" in result.note
    assert not result.data


def _user() -> User:
    return User({"id": "u1", "username": "sam", "password": "x"})


def _get(app, url, conversation=OWNED, message=None, blob=None):
    with (
        patch("flask_login.utils._get_user", return_value=_user()),
        patch("chat_kit.routes.chat.conversations.get_conversation", return_value=conversation),
        patch("chat_kit.routes.chat.conversations.get_message", return_value=message) as get,
        patch("chat_kit.routes.chat.workspace_files.get", side_effect=blob) as get_blob,
    ):
        return app.test_client().get(url), get, get_blob


def test_an_answer_downloads_as_a_word_attachment(app):
    message = {"role": "assistant", "content": ANSWER}
    response, _, _ = _get(
        app, f"/api/conversations/{CONVERSATION_ID}/messages/m1/docx", message=message
    )

    assert response.status_code == 200
    assert response.mimetype.endswith("wordprocessingml.document")
    assert response.headers["Content-Disposition"].startswith('attachment; filename="Opening')
    assert Document(io.BytesIO(response.data)).paragraphs[0].text == "Defence opening"


def test_another_users_answer_is_a_404(app):
    response, get_message, _ = _get(
        app, f"/api/conversations/{CONVERSATION_ID}/messages/m1/docx", conversation=None
    )

    assert response.status_code == 404
    assert not get_message.called


def test_a_users_own_message_is_not_offered_as_an_answer(app):
    message = {"role": "user", "content": "Draft me an opening."}
    response, _, _ = _get(
        app, f"/api/conversations/{CONVERSATION_ID}/messages/m1/docx", message=message
    )

    assert response.status_code == 404


class _Blob:
    def __init__(self, data: bytes):
        self.data, self.size = data, len(data)

    def download_as_bytes(self):
        return self.data


def test_the_viewer_gets_a_word_file_as_text(app):
    blob = _Blob(docx_export.to_docx(ANSWER))
    response, _, _ = _get(
        app,
        f"/api/conversations/{CONVERSATION_ID}/docx-text/outputs/opening.docx",
        blob=lambda workspace, path: blob,
    )

    assert response.status_code == 200
    assert response.json["text"].startswith("# Defence opening")


def test_the_viewer_route_refuses_a_path_outside_the_workspace(app):
    def outside(workspace, path):
        raise ValueError("outside the workspace")

    response, _, _ = _get(
        app, f"/api/conversations/{CONVERSATION_ID}/docx-text/..%2Fother/x.docx", blob=outside
    )

    assert response.status_code == 404


def test_the_viewer_says_so_when_a_file_is_not_a_word_document(app):
    response, _, _ = _get(
        app,
        f"/api/conversations/{CONVERSATION_ID}/docx-text/notes.docx",
        blob=lambda workspace, path: _Blob(b"not a zip"),
    )

    assert response.status_code == 422
    assert "not a Word document" in response.json["error"]
