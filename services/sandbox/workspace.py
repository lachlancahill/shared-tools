"""
Where a workspace's files live, and how they survive scale-to-zero.

The rule this module implements is the one research/0023 settled on: **state
lives in files, not in a process.** A shell that stays alive between tool calls
is a session server, and Cloud Run throttles CPU to near zero between requests
and discards instances at scale-to-zero - research/0013 established that a
session server needs a warm instance, and a warm instance costs about the whole
cloud budget.

So GCS is the source of truth and the local disk is a cache, with three rules:

* **One workspace is resident at a time** (research/0052). A request for a
  different one wipes the instance first (`tenancy.land`) and hydrates from
  nothing. That is what keeps one user's files out of reach of the next user's
  code; it used to keep every workspace side by side, where `ls ..` found them.
* **Push after anything that wrote.** A turn can end at any moment - the user
  presses stop, the provider fails, the instance goes away - and whatever the
  model has already done to the workspace should survive it. The same reasoning
  as `_persist` in the chat app: work that was paid for is not thrown away.
* **Every call re-reads GCS.** The service runs several instances, one
  conversation each, so consecutive calls in one turn can land on different
  warm instances. Re-reading only on a turn's first call (research/0026) let a
  later call see an instance's stale copy: a file written on one instance was
  missing on the next and back on the one after (chat suggestion 325ed302,
  shared-tools research/0022). A re-read is one listing and downloads only what
  changed.
* **Each side's deletions reach the other.** The app writes here too - a file
  the user uploads, or deletes from a project's page - so this keeps a record of
  what it last saw of each file (its GCS generation, and its size and mtime on
  disk). A re-read downloads what changed in GCS and deletes locally what was
  deleted there; a push uploads what changed on disk and deletes in GCS only
  what this instance itself had and the model has since removed. Before 0052
  hydration was additive and push mirrored the whole local tree, so a file the
  user deleted came back on the next push.

Access to GCS is the **request's**, not the service's: the chat app sends a
token scoped to this one workspace's prefix, and the service account itself
holds no role on the bucket. A token stolen by model code reaches only the files
that code can already read.

Concurrent writers are not defended against beyond the generation checks: one
turn runs per workspace at a time (the chat app refuses a second turn in the same
project), and this service runs at `containerConcurrency: 1`.
"""

import logging
import os
from pathlib import Path

from google.api_core import exceptions as google_exceptions
from google.cloud import storage
from google.oauth2.credentials import Credentials

import tenancy

logger = logging.getLogger(__name__)

BUCKET = os.environ.get("WORKSPACE_BUCKET", "")
PREFIX = "workspaces"

# The most one workspace may accumulate. A model that writes a 3 GB
# intermediate file would otherwise take the instance down with it, and push a
# workspace nobody can afford to move back and forth. Cloud Run's filesystem is
# in memory, so this is also a memory limit.
MAX_WORKSPACE_BYTES = 500_000_000

# The workspace's package manifest.
#
# Seeded empty rather than left to the model, for two reasons. `uv add` refuses
# to run without one, and telling the model to `uv init` first is a wasted tool
# call on the commonest thing it will want to do. And this file is how an install
# survives the instance that served it (research/0024): the packages live in the
# venv and die with it, the manifest is two kilobytes and lives in GCS.
#
# `[tool.sandbox]` is not decoration. `app._restore` runs `uv sync` from this
# file on a cold landing, and it must not do that to a pyproject.toml the *user*
# uploaded - a repository someone attached for review would otherwise have its
# dependencies installed into our venv. The marker is what tells them apart, and
# uv preserves unknown tables when it edits the file.
MANIFEST = "pyproject.toml"
MANIFEST_TEMPLATE = """\
# Created by the code execution environment.
#
# `uv add <package>` records what this workspace needs here, and the
# environment reinstalls from it after an idle period. Deleting it loses nothing
# but that - installed packages are still installed until the environment sleeps.

[project]
name = "workspace"
version = "0.0.0"
requires-python = ">=3.13"
dependencies = []

[tool.sandbox]
managed = true
"""

# The workspace on local disk right now, or None before the first landing.
_resident: str | None = None
# What this instance last agreed with GCS about, per relative path:
# (generation, size on disk, mtime_ns on disk).
_synced: dict[str, tuple[int, int, int]] = {}


def client_for(token: str) -> storage.Client:
    """
    A storage client acting with the request's token and nothing else.

    `project=None` is the client's own way of saying no project: none is needed
    for object reads and writes, and leaving it to be inferred would ask the
    metadata server - whose credentials are exactly what this avoids using.
    """
    return storage.Client(project=None, credentials=Credentials(token))


def _safe_id(workspace_id: str) -> str:
    """
    Reject anything that is not a plain identifier.

    The id becomes a GCS prefix, so a value containing `..` or a slash would read
    and write another workspace's files. The chat app generates it; this is the
    check that it still is by the time it gets here. The scoped token would
    refuse the access anyway - this makes it a clear error rather than a 403.
    """
    if not workspace_id or not all(c.isalnum() or c in "-_" for c in workspace_id):
        raise ValueError(f"Unusable workspace id: {workspace_id!r}")
    return workspace_id


def resolve(path: str) -> Path:
    """
    Resolve a model-supplied path inside the resident workspace, or refuse.

    The model chooses this string, so it is untrusted. Resolving first and then
    checking containment is what catches `..`, an absolute path, and a symlink
    pointing out of the tree - a prefix check on the raw string catches none of
    the three. It matters more now the service runs as root: a link the model
    planted would otherwise let the service read or write anything.
    """
    root = tenancy.WORKSPACE.resolve()
    candidate = (root / path.lstrip("/")).resolve()

    if candidate != root and root not in candidate.parents:
        raise ValueError(f"Path {path!r} is outside the workspace.")
    return candidate


def size_bytes() -> int:
    """How much the workspace currently holds."""
    return sum(size for size, _ in _local_files().values())


def ensure(client: storage.Client | None, workspace_id: str) -> bool:
    """
    Make this workspace the resident one, returning whether it landed cold.

    `cold` is reported rather than hidden because it is the difference the user
    feels: a cold landing pays for a download and a reinstall the warm one does
    not, and the UI says so instead of appearing to hang.

    A warm landing still re-reads GCS: the app may have written to the workspace
    since (research/0026), and so may another instance of this service. It is not
    a cold landing - the tenant keeps its venv.
    """
    global _resident
    _safe_id(workspace_id)

    if _resident == workspace_id:
        _hydrate(client, workspace_id)
        return False

    # Forgotten before the wipe, so a landing that fails part way leaves nothing
    # resident and the next request starts again from scratch.
    _resident = None
    _synced.clear()
    tenancy.land()
    _hydrate(client, workspace_id)
    _seed_manifest(tenancy.WORKSPACE)
    _resident = workspace_id
    return True


def _prefix(workspace_id: str) -> str:
    return f"{PREFIX}/{_safe_id(workspace_id)}/"


def _hydrate(client: storage.Client | None, workspace_id: str) -> int:
    """
    Bring the local copy in line with GCS, returning how many files came down.

    Downloads what is new or has a different generation, and deletes locally what
    this instance had and GCS no longer does. A local file GCS never had is left
    alone: it can only be the model's own, and push is what sends it.
    """
    if client is None:
        return 0

    prefix = _prefix(workspace_id)
    listed: set[str] = set()
    downloaded = 0
    for blob in client.bucket(BUCKET).list_blobs(prefix=prefix):
        relative = blob.name[len(prefix) :]
        if not relative or relative.endswith("/"):
            continue
        listed.add(relative)

        known = _synced.get(relative)
        if known and known[0] == blob.generation and (tenancy.WORKSPACE / relative).is_file():
            continue

        # A link the model left where a file is about to land would otherwise
        # send the service's write wherever it points - so it goes before the
        # path is resolved, and the resolve refuses a linked directory above it.
        planted = tenancy.WORKSPACE / relative
        if planted.is_symlink():
            planted.unlink()
        destination = _destination(relative)
        tenancy.make_directories(destination.parent)
        blob.download_to_filename(str(destination))
        tenancy.give(destination)
        stat = destination.lstat()
        _synced[relative] = (blob.generation, stat.st_size, stat.st_mtime_ns)
        downloaded += 1

    for relative in [name for name in _synced if name not in listed]:
        target = tenancy.WORKSPACE / relative
        if target.is_file() or target.is_symlink():
            target.unlink()
        del _synced[relative]

    logger.info("Hydrated workspace %s with %d file(s)", workspace_id, downloaded)
    return downloaded


def _destination(relative: str) -> Path:
    """Where a GCS object lands locally, refused if it would land outside."""
    destination = resolve(relative)
    if destination == tenancy.WORKSPACE.resolve():
        raise ValueError(f"Unusable object name: {relative!r}")
    return destination


def _seed_manifest(root: Path) -> None:
    """
    Give a workspace a package manifest if it has none.

    After hydration rather than before, so a workspace that already has one -
    ours, edited by `uv add`, or the user's own upload - keeps it untouched.
    """
    manifest = root / MANIFEST
    if manifest.exists():
        return
    manifest.write_text(MANIFEST_TEMPLATE, encoding="utf-8")
    tenancy.give(manifest)


def _local_files() -> dict[str, tuple[int, int]]:
    """
    Every regular file in the workspace, as relative path -> (size, mtime_ns).

    Links are skipped, never followed. The model can point one anywhere - at
    `/proc/1/environ`, say - and the service reading it as root would upload
    whatever it found.
    """
    root = tenancy.WORKSPACE
    found: dict[str, tuple[int, int]] = {}
    for directory, _, names in os.walk(root, followlinks=False):
        for name in names:
            path = Path(directory) / name
            stat = path.lstat()
            if not path.is_symlink() and path.is_file():
                found[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return found


def push(client: storage.Client | None, workspace_id: str) -> None:
    """
    Write what changed in the workspace back to GCS, and delete what was removed.

    Only what changed since this instance last agreed with GCS is uploaded, which
    is what makes a project's workspace - shared by every conversation in it and
    so larger than one conversation's - affordable to push after every command.
    """
    if client is None:
        return

    files = _local_files()
    total = sum(size for size, _ in files.values())
    if total > MAX_WORKSPACE_BYTES:
        raise ValueError(
            f"The workspace holds {total / 1_000_000:.0f} MB, over the "
            f"{MAX_WORKSPACE_BYTES / 1_000_000:.0f} MB limit. Delete files you no longer need."
        )

    bucket = client.bucket(BUCKET)
    prefix = _prefix(workspace_id)
    uploaded = 0
    for relative, (size, mtime) in files.items():
        known = _synced.get(relative)
        if known and known[1:] == (size, mtime):
            continue
        blob = bucket.blob(prefix + relative)
        # O_NOFOLLOW: the file was a regular file when listed, and the tenant's
        # processes are dead, but a link swapped in since must still not be read.
        descriptor = os.open(tenancy.WORKSPACE / relative, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as handle:
            blob.upload_from_file(handle, size=size)
        _synced[relative] = (blob.generation, size, mtime)
        uploaded += 1

    removed = 0
    for relative in [name for name in _synced if name not in files]:
        generation = _synced.pop(relative)[0]
        try:
            # Only the version this instance saw. One written since - the user
            # uploading a new copy - is not the model's to delete.
            bucket.blob(prefix + relative).delete(if_generation_match=generation)
            removed += 1
        except (google_exceptions.NotFound, google_exceptions.PreconditionFailed):
            pass

    if uploaded or removed:
        logger.info(
            "Pushed workspace %s: %d uploaded, %d deleted, %d bytes held",
            workspace_id,
            uploaded,
            removed,
            total,
        )
