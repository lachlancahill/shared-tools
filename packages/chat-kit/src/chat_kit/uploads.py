"""
Direct-to-GCS uploads: the session the browser uploads to, and the commit.

A file no longer travels through the chat container as base64. The browser asks
for a session, PUTs the bytes straight to a staging object, and the message
carries only a name and an upload id. The app then copies the object into the
workspace with a server-side GCS copy, so a 200 MB scan never has to fit in a
Cloud Run request or in this process's memory (research/0069).

The staging prefix is per user and outside `workspaces/`, so the sandbox cannot
see it. Anything abandoned is deleted by the bucket's lifecycle rule.
"""

import logging
import uuid
from base64 import b64decode
from collections.abc import Sequence
from dataclasses import dataclass

from chat_kit import attachments, constants, workspace_files

logger = logging.getLogger(__name__)


class UploadError(ValueError):
    """A request that cannot be satisfied, with a message the user can act on."""


@dataclass(frozen=True)
class UploadRef:
    """What a chat request carries for one file: its name and where it came from."""

    name: str
    upload_id: str = ""
    data: str = ""


def references(files: Sequence[dict]) -> list[UploadRef]:
    """
    The file handles in a chat request, before the conversation exists.

    The conversation (and therefore its workspace) is not known until the route
    has resolved it, so this is the cheap first pass: names for emptiness and
    naming, and the ids to commit afterwards.
    """
    refs = [
        UploadRef(
            # A filename is a path component and a label, not a place to park a
            # message; a browser name is already short, and a hand-made one is
            # not allowed to bloat the stored message.
            name=str(entry.get("name") or "unnamed")[:255],
            upload_id=str(entry.get("upload_id") or ""),
            data=str(entry.get("data") or ""),
        )
        for entry in files[: constants.MAX_ATTACHMENTS]
    ]
    if len(files) > constants.MAX_ATTACHMENTS:
        logger.info(
            "Message carried %d attachments; kept the first %d",
            len(files),
            constants.MAX_ATTACHMENTS,
        )
    return refs


def create_session(user_id: str, name: str, size: int, origin: str | None) -> dict:
    """
    Start a direct upload, or report that this deployment uses the inline path.

    Without a workspace bucket - a local run - there is nowhere to upload to, so
    the browser inlines the bytes as it did before direct uploads. That path is
    still bounded by the request size; the deployed app always has a bucket.
    """
    if not constants.WORKSPACE_BUCKET:
        return {"mode": "inline"}
    if size > constants.MAX_ATTACHMENT_BYTES:
        raise UploadError(
            f"{name} is {size / 1_000_000:.0f} MB, over the "
            f"{constants.MAX_ATTACHMENT_BYTES // 1_000_000} MB limit."
        )
    waiting = workspace_files.staged_bytes(user_id)
    if waiting + size > constants.MAX_STAGED_BYTES:
        raise UploadError(
            "Too many files are waiting to send. Send or remove them, then try again."
        )
    upload_id = str(uuid.uuid4())
    url = workspace_files.create_upload_session(user_id, upload_id, size, origin)
    logger.info("Upload session for %s (%d bytes) for user %s", name, size, user_id)
    return {"mode": "direct", "upload_id": upload_id, "url": url}


def _inline(ref: UploadRef) -> attachments.UploadedFile:
    """The local fallback: a data URL from the browser, decoded here."""
    encoded = ref.data.split(",", 1)[-1] if "," in ref.data else ref.data
    raw = b64decode(encoded, validate=False)
    if len(raw) > constants.MAX_INLINE_ATTACHMENT_BYTES:
        return attachments.UploadedFile(
            name=ref.name,
            size=len(raw),
            note=(
                f"{len(raw) / 1_000_000:.0f} MB is over the "
                f"{constants.MAX_INLINE_ATTACHMENT_BYTES // 1_000_000} MB limit for a "
                "local run without a workspace bucket"
            ),
        )
    return attachments.UploadedFile.inline(ref.name, raw)


def _preview(blob, size: int) -> tuple[bytes | None, bytes, str]:
    """Download a small file whole, or only the head of a large one."""
    try:
        if size <= constants.MAX_ATTACHMENT_PREVIEW_BYTES:
            return blob.download_as_bytes(), b"", ""
        return None, blob.download_as_bytes(start=0, end=constants.ATTACHMENT_HEAD_BYTES - 1), ""
    except Exception:
        logger.exception("Could not read staged upload %s", blob.name)
        return None, b"", "it could not be read"


def take(
    refs: Sequence[UploadRef],
    *,
    user_id: str,
    workspace_id: str,
    stage_files: bool,
    preview: bool = True,
    strict: bool = False,
) -> list[attachments.UploadedFile]:
    """
    Turn upload references into files, staging and previewing as needed.

    Every reference produces a file, even when it failed: a message the user can
    see attached must be mentioned to the model. `strict` is for a project
    upload, where a failure is a 400 rather than a note; it validates the whole
    batch before moving anything, so a bad second file does not leave the first
    half-uploaded.
    """
    if not refs:
        return []
    if not constants.WORKSPACE_BUCKET:
        return [_inline(ref) for ref in refs]

    if stage_files:
        try:
            used = workspace_files.workspace_bytes(workspace_id)
        except Exception:
            # A listing failure must not lose the message; the sandbox has its
            # own cap and will say so if the copy really did fill the workspace.
            logger.exception("Could not measure workspace %s", workspace_id)
            used = 0
        room = constants.MAX_WORKSPACE_BYTES - used
    else:
        room = 0
    total = 0
    accepted: list[tuple[int, UploadRef, object, int]] = []
    rejected: list[tuple[int, UploadRef, int, str]] = []

    def discard_accepted() -> None:
        """A strict batch is all or nothing; do not leave its earlier files behind."""
        for _, _, staged, _ in accepted:
            workspace_files.discard(staged)

    for index, ref in enumerate(refs):
        try:
            blob = workspace_files.staging_blob(user_id, ref.upload_id)
        except Exception:
            logger.exception("Could not look up staged upload %s", ref.upload_id)
            error = "the upload could not be checked just now; try again"
            if strict:
                discard_accepted()
                raise UploadError(f"{ref.name}: {error}") from None
            rejected.append((index, ref, 0, error))
            continue
        if blob is None:
            error = "the upload did not arrive or has expired; attach it again"
            if strict:
                discard_accepted()
                raise UploadError(f"{ref.name}: {error}")
            rejected.append((index, ref, 0, error))
            continue

        size = blob.size or 0
        error = ""
        if size > constants.MAX_ATTACHMENT_BYTES:
            error = f"it is over the {constants.MAX_ATTACHMENT_BYTES // 1_000_000} MB limit"
        elif total + size > constants.MAX_TOTAL_ATTACHMENT_BYTES:
            error = (
                f"it would put the message over the "
                f"{constants.MAX_TOTAL_ATTACHMENT_BYTES // 1_000_000} MB total"
            )
        elif stage_files and size > room:
            error = "the workspace is full; delete files you no longer need and try again"

        if error:
            workspace_files.discard(blob)
            if strict:
                discard_accepted()
                raise UploadError(f"{ref.name}: {error}")
            rejected.append((index, ref, size, error))
            continue

        total += size
        accepted.append((index, ref, blob, size))

    results: list[attachments.UploadedFile | None] = [None] * len(refs)

    for index, ref, blob, size in accepted:
        path = ""
        note = ""
        if stage_files:
            path = attachments.workspace_path(ref.name)
            try:
                workspace_files.move_to_workspace(workspace_id, blob, path)
                room -= size
            except Exception:
                logger.exception("Could not move %s into workspace %s", ref.name, workspace_id)
                path = ""
                note = "it could not be placed in the workspace"

        if path:
            try:
                source = workspace_files.get(workspace_id, path)
            except Exception:
                logger.exception("Could not read back %s from workspace %s", path, workspace_id)
                source = None
        else:
            source = blob
        raw, head, read_error = (None, b"", "")
        if source is None:
            read_error = "it could not be read back from the workspace"
        elif preview:
            raw, head, read_error = _preview(source, size)
        if note and read_error:
            read_error = f"{note}; {read_error}"
        elif note:
            read_error = note

        if not path and source is not None:
            # Not staged (no code environment), or the copy failed. The bytes
            # are still useful for this turn, but the staging object is not.
            workspace_files.discard(source)

        results[index] = attachments.UploadedFile(
            name=ref.name,
            size=size,
            raw=raw,
            path=path,
            head=head,
            note=read_error,
        )

    for index, ref, size, error in rejected:
        results[index] = attachments.UploadedFile(name=ref.name, size=size, note=error)

    return [file for file in results if file is not None]
