"""
A workspace's files in GCS, from the chat app's side.

A workspace is `gs://<bucket>/workspaces/{workspace_id}/`. A conversation outside
a project is its own workspace (its id is the workspace id); every conversation
in a project shares the project's, `project-{project_id}` (research/0052). The
sandbox service writes it after every command that changed it
(services/sandbox/workspace.py), so by the time a tool call returns, GCS already
holds what the model wrote. This module is the app reading and writing it
directly: downloads, uploads, the project page's file list, and deletion.

Three things about that are deliberate.

**GCS is read directly rather than through the sandbox service.** The bucket is
the source of truth, the app already holds object admin on it (granted by
`deploy_sandbox.sh` so that deleting a conversation deletes its files), and going
this way means a download does not wake a service that has scaled to zero. A
user clicking a link from last week should not pay a cold start.

**Containment is checked here, not left to the caller.** The path arrives from
two untrusted places - the model, when it shares a file, and the URL, when the
user fetches one - so the same rule the sandbox applies to its filesystem
(`workspace.resolve`) has to apply to object names as well. GCS does not resolve
`..` in a name, so the traversal fails as a missing object rather than a leak;
the check is what makes that a property we hold rather than an accident of the
storage layer.

**Nothing here decides a content type.** That belongs to the route, and the
answer there is always `application/octet-stream` - see routes/chat.py.
"""

import logging
import posixpath
import re
import uuid

from chat_kit import constants

logger = logging.getLogger(__name__)

PREFIX = "workspaces"

# Where a browser's direct upload lands before the message that names it is sent.
# It sits outside `workspaces/` on purpose: the sandbox is scoped to one workspace
# prefix, and a staging object is not a file the model should see. The bucket's
# lifecycle rule deletes anything left here after a day (research/0069).
STAGING_PREFIX = "staging"

# How much of a file is read at a time when streaming it to the browser. A
# workspace may hold hundreds of megabytes (the sandbox caps it at 500 MB), and
# the chat container has 512 MiB - so the download is chunked and never held
# whole in memory.
CHUNK_BYTES = 256 * 1024

# The workspace id becomes part of an object name, so it has to be a plain
# identifier. It is a Firestore document id, or one with a prefix, everywhere it
# is generated; this is the check that it still is by the time it reaches storage.
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")

# A project's workspace id. Prefixed so it can never equal a conversation's: both
# are UUIDs, and a UUID does not start with a word.
PROJECT_WORKSPACE_PREFIX = "project-"

# Paths the project page never lists. The PDF reader's page cache is the app's,
# one file per page, and the user's view is of their project (research/0070).
_HIDDEN_FROM_LISTING = (f"{constants.PDF_CACHE_FOLDER}/",)

# A tidy removes only what is provably disposable. `uploads/` is the user's
# record and the PDF cache can hold paid OCR, so neither is touched.
_TIDY_PROTECTED = ("uploads/", f"{constants.PDF_CACHE_FOLDER}/")
_TIDY_NAMES = {".DS_Store"}
_TIDY_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
_TIDY_SUFFIXES = (".pyc", ".pyo")


def project_workspace(project_id: str) -> str:
    """The workspace every conversation in this project shares."""
    return f"{PROJECT_WORKSPACE_PREFIX}{project_id}"


_client = None


def storage_client():
    """The storage client, created once per process and shared by both buckets."""
    global _client
    if _client is None:
        # Lazily imported for the same reason as data/conversations.py does it:
        # most requests never touch storage, and app import is already ~2 s of a
        # 6.88 s cold start (research/0010).
        from google.cloud import storage

        _client = storage.Client()
    return _client


def bucket():
    """The workspace bucket."""
    return storage_client().bucket(constants.WORKSPACE_BUCKET)


def _root(workspace_id: str) -> str:
    if not SAFE_ID.match(workspace_id or ""):
        raise ValueError(f"Unusable workspace id: {workspace_id!r}")
    return f"{PREFIX}/{workspace_id}"


def object_name(workspace_id: str, path: str) -> str:
    """
    The GCS object name for one file in a workspace, or refuse.

    Normalising first and then checking containment is what catches `..`, an
    absolute path, and the mixed forms of both - a prefix check on the raw string
    catches none of them.
    """
    root = _root(workspace_id)
    candidate = posixpath.normpath(f"{root}/{path.lstrip('/')}")

    if not candidate.startswith(f"{root}/"):
        raise ValueError(f"Path {path!r} is outside the workspace.")
    return candidate


def get(workspace_id: str, path: str):
    """
    The blob for one workspace file, or None if there is no such file.

    Raises ValueError for a path outside the workspace. The caller answers both
    the same way - see the route - so that a probe cannot tell "refused" from
    "not there".
    """
    # Validated before the bucket is looked at, so a refused path raises whether
    # or not the feature is configured - the guard should not be something a
    # deployment can switch off by accident.
    name = object_name(workspace_id, path)
    if not constants.WORKSPACE_BUCKET:
        return None

    # get_blob, not blob: it returns None for a missing object and populates the
    # size, which is one round trip for both questions.
    return bucket().get_blob(name)


def upload(workspace_id: str, path: str, data: bytes) -> str:
    """
    Put one file into a workspace, returning its path.

    This is how a file the *user* uploaded reaches the code environment. It goes
    in as raw bytes, which is the whole point: extraction gives the model the
    text of a PDF, but only the bytes let it open a spreadsheet with polars or a
    document with python-docx - and for a binary there is no text at all, so
    before this the one case the sandbox exists for was the one case its input
    could not reach it.

    Writing to GCS rather than to the sandbox: the app already has the bytes in
    hand, and going through the service would mean waking it - a cold start
    charged to the user's message rather than to the first thing that needs code.

    Raises whatever the storage client raises. The caller turns that into a note
    on the file rather than an error, because a file that could not be staged is
    still a file the model should be told about.
    """
    name = object_name(workspace_id, path)
    if not constants.WORKSPACE_BUCKET:
        raise RuntimeError("No workspace bucket is configured.")

    bucket().blob(name).upload_from_string(data)
    logger.info("Staged %s (%d bytes) into workspace %s", path, len(data), workspace_id)
    return path


def _staging_root(user_id: str) -> str:
    """The staging prefix belonging to one user, refused if the id is not plain."""
    if not SAFE_ID.match(user_id or ""):
        raise ValueError(f"Unusable user id: {user_id!r}")
    return f"{STAGING_PREFIX}/{user_id}"


def staging_blob(user_id: str, upload_id: str):
    """
    The staged object for one upload, or None if the id is malformed or absent.

    The upload id is the browser's handle; the object's name is built here from
    the *authenticated* user id, so one user's id cannot name another's object
    even if it is guessed.
    """
    try:
        if str(uuid.UUID(upload_id)) != upload_id:
            return None
    except (TypeError, ValueError):
        return None
    if not constants.WORKSPACE_BUCKET:
        return None
    return bucket().get_blob(f"{_staging_root(user_id)}/{upload_id}")


def create_upload_session(user_id: str, upload_id: str, size: int, origin: str | None) -> str:
    """
    Mint a resumable GCS session for one staging object and return its URL.

    The browser PUTs the bytes to that URL, so a 200 MB file never enters this
    container. `origin` binds the session to the page that asked for it, and
    `size` is the ceiling GCS will accept. The object is not created until the
    upload completes.
    """
    if not constants.WORKSPACE_BUCKET:
        raise RuntimeError("No workspace bucket is configured.")
    blob = bucket().blob(f"{_staging_root(user_id)}/{upload_id}")
    return blob.create_resumable_upload_session(
        content_type="application/octet-stream",
        size=size,
        origin=origin,
    )


def staged_bytes(user_id: str) -> int:
    """How many bytes this user currently has waiting in staging."""
    if not constants.WORKSPACE_BUCKET:
        return 0
    prefix = f"{_staging_root(user_id)}/"
    return sum(blob.size or 0 for blob in bucket().list_blobs(prefix=prefix))


def workspace_bytes(workspace_id: str) -> int:
    """How many bytes a workspace holds, for the same 500 MB ceiling the sandbox uses."""
    if not constants.WORKSPACE_BUCKET:
        return 0
    prefix = f"{_root(workspace_id)}/"
    return sum(blob.size or 0 for blob in bucket().list_blobs(prefix=prefix))


def move_to_workspace(workspace_id: str, blob, path: str) -> str:
    """
    Copy a staged object into a workspace and delete the staging copy.

    A server-side copy, so the bytes never come down to this container. The
    delete comes after the copy: if it fails, the lifecycle rule will take the
    staging object, and the workspace already has the file.
    """
    destination = object_name(workspace_id, path)
    bucket().copy_blob(blob, bucket(), destination, timeout=300)
    try:
        blob.delete()
    except Exception:
        # The copy succeeded, which is what the message needs. A staging object
        # left behind is bounded by the lifecycle rule and the staging quota.
        logger.exception("Could not delete staged upload %s after copying it", blob.name)
    logger.info("Moved %s into workspace %s at %s", blob.name, workspace_id, path)
    return path


def discard(blob) -> None:
    """Delete a staged object the message refused, so it cannot count against the quota."""
    try:
        blob.delete()
    except Exception:
        logger.exception("Could not delete staged upload %s", blob.name)


def list_files(workspace_id: str) -> list[dict]:
    """
    Every file in a workspace, as {path, bytes, updated}, sorted by path.

    For the project page and the files panel. One listing call: a workspace is
    capped at 500 MB by the sandbox, and a project's is a few hundred files at
    most, so there is no paging to do. The PDF reader's page cache is left out:
    it is the app's, not the project's, and one file per page would drown the
    tree (research/0070).
    """
    root = f"{_root(workspace_id)}/"
    if not constants.WORKSPACE_BUCKET:
        return []
    items = []
    for blob in bucket().list_blobs(prefix=root):
        relative = blob.name[len(root) :]
        if not relative or relative.startswith(_HIDDEN_FROM_LISTING):
            continue
        items.append(
            {
                "path": relative,
                "bytes": blob.size or 0,
                "updated": blob.updated.isoformat() if blob.updated else None,
            }
        )
    return items


def read_text(workspace_id: str, path: str, max_chars: int) -> tuple[str, bool]:
    """
    A workspace file as text, cut to `max_chars`: (text, whether it was cut).

    ("", False) when there is no such file, which for `PROJECT.md` is every new
    project - the model writes it, not the app. Bytes are read only as far as the
    cap can need (4 per character at most), so a model that let the file grow to
    megabytes costs no more than one that kept it short.
    """
    blob = get(workspace_id, path)
    if blob is None:
        return "", False
    raw = blob.download_as_bytes(end=max_chars * 4)
    text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars or (blob.size or 0) > len(raw)
    return text[:max_chars], truncated


def delete(workspace_id: str, path: str) -> bool:
    """Delete one file from a workspace. False if there was no such file."""
    blob = get(workspace_id, path)
    if blob is None:
        return False
    blob.delete()
    logger.info("Deleted %s from workspace %s", path, workspace_id)
    return True


def tidy(workspace_id: str) -> int:
    """
    Remove empty files and runtime caches, returning how many objects went.

    Deliberately deterministic: it deletes only what cannot be a reading, a
    source or an output - zero bytes, Python and test caches, and OS litter.
    `uploads/` is the user's record and `documents/` is the PDF reader's cache,
    so both are left alone. Anything that needs judgement is a chat, not this
    (research/0070).
    """
    root = f"{_root(workspace_id)}/"
    if not constants.WORKSPACE_BUCKET:
        return 0
    removed = 0
    for blob in bucket().list_blobs(prefix=root):
        relative = blob.name[len(root) :]
        if not relative or relative.startswith(_TIDY_PROTECTED):
            continue
        if _disposable(relative, blob.size or 0):
            blob.delete()
            removed += 1
    logger.info("Tidied workspace %s: removed %d file(s)", workspace_id, removed)
    return removed


def _disposable(path: str, size: int) -> bool:
    """Whether a workspace file is provably not worth keeping."""
    if size == 0:
        return True
    parts = path.split("/")
    if parts[-1] in _TIDY_NAMES or path.endswith(_TIDY_SUFFIXES):
        return True
    return any(part in _TIDY_DIRS for part in parts[:-1])


def delete_workspace(workspace_id: str) -> int:
    """
    Delete every file in a workspace, returning how many.

    Raises on a storage failure. The caller deciding what that means is the
    point: a project that could not be emptied must not then be forgotten.
    """
    if not constants.WORKSPACE_BUCKET:
        return 0
    blobs = list(bucket().list_blobs(prefix=f"{_root(workspace_id)}/"))
    for blob in blobs:
        blob.delete()
    return len(blobs)


class _Sink:
    """
    A write-only file that hands what is written to a generator.

    `zipfile` writes to a file object; Flask streams from an iterator. This is
    the join, and it is what lets a 500 MB workspace leave as a zip without the
    whole archive ever being in a 512 MiB container's memory. zipfile handles an
    unseekable output by writing data descriptors after each member.
    """

    def __init__(self):
        self.chunks: list[bytes] = []
        self.offset = 0

    def write(self, data: bytes) -> int:
        self.chunks.append(bytes(data))
        self.offset += len(data)
        return len(data)

    def tell(self) -> int:
        return self.offset

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        out = b"".join(self.chunks)
        self.chunks.clear()
        return out


def export_zip(workspace_id: str, folder: str):
    """
    Yield a zip of the whole workspace, one file at a time, under `folder/`.

    Each file is copied in chunks from GCS into the archive, and the archive is
    yielded as it grows. What the user takes away is exactly what the model
    works from, including `PROJECT.md`.
    """
    import zipfile

    sink = _Sink()
    root = f"{_root(workspace_id)}/"
    with zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for blob in bucket().list_blobs(prefix=root) if constants.WORKSPACE_BUCKET else []:
            relative = blob.name[len(root) :]
            if not relative:
                continue
            with (
                archive.open(f"{folder}/{relative}", mode="w", force_zip64=True) as member,
                blob.open("rb") as reader,
            ):
                while chunk := reader.read(CHUNK_BYTES):
                    member.write(chunk)
                    yield sink.drain()
    yield sink.drain()


def stream(blob):
    """
    Yield a blob's bytes in chunks, closing the underlying reader afterwards.

    A generator rather than `download_as_bytes` because a workspace file can be
    far larger than the container's memory, and Flask can stream this straight
    to the client.
    """
    with blob.open("rb") as reader:
        while chunk := reader.read(CHUNK_BYTES):
            yield chunk
