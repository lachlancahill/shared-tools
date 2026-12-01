"""
The code execution service.

A separate Cloud Run service, reached only by the chat app over IAM-authenticated
HTTP. It exists for three reasons, in the order they mattered (research/0023):

1. **Blast radius.** A model running a heavy job cannot disrupt chat for anyone
   else. The chat service keeps its own CPU, its own memory and its own cold
   start.
2. **Credentials.** This container holds no API keys, no session secret and no
   Firestore access. Its service account is deliberately empty apart from the
   one workspace bucket, so code the model wrote inherits nothing worth having.
3. **Model-agnosticism.** The tools that reach this are ordinary entries in the
   chat app's tool registry, so they work on every tool-capable model rather
   than the one provider that hosts a code interpreter.

## What is isolated, and what is not

**Code the model writes can reach the internet** - Cloud Run sandboxes are not
enabled, and egress cannot be denied without a VPC connector (research/0023).
So what matters is what that code can *see*, and since research/0052 that is
one workspace and nothing else:

* **No credentials.** The service account holds no role on the workspace bucket.
  Each request carries a token the chat app minted for that one workspace's
  prefix, kept in this process and never handed to the child, so the metadata
  server's token is worthless and a stolen request token reaches only files the
  thief can already read.
* **No other tenant.** One workspace is resident at a time, and a different one
  landing wipes everything the previous tenant could write (`tenancy.land`).
* **Not the service.** Model code runs as its own user; the service runs as
  root and owns its code and the baked venv.

Also in force: per-command CPU, file-size and process-count rlimits, a
wall-clock timeout, the tenant's processes killed after every command, output
caps, and every model-supplied path resolved and checked for containment.

## Installing packages

The model may install libraries at runtime, and the environment below is what
makes that work rather than appear to (research/0024). Everything installed lands
in `/srv/.venv`, the venv `python` on the model's PATH actually runs, and lasts
as long as the instance - so the durable record is the workspace's
`pyproject.toml`, restored with `uv sync --inexact` on a cold landing.

Every install is reported back to the chat app in the response, which counts it.
That count is the demand signal for what should be baked into the image instead.
"""

import logging
import os
import resource
import subprocess
import time
import tomllib
from pathlib import Path

from flask import Flask, abort, jsonify, request

import tenancy
import workspace
from browse import browse as browse_page
from fetch import fetch as fetch_page
from render import render as render_page

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Cross-project consumers need public-page tools, not code or workspace access.
WEB_ONLY = os.environ.get("WEB_ONLY") == "true"

# How long one command may run. The chat app's own turn budget is far larger
# (1200s); this is per command, so a runaway loop costs one tool call rather
# than the turn. The model is told the number so it can size its own work.
DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 300

# How much of a command's output is returned. The model pays for every character
# of this in its context, and a single `cat` of a large file would otherwise
# blow the turn's budget in one call.
MAX_OUTPUT_CHARS = 30_000

# How much of a file `read_file` returns in one call without an explicit limit.
DEFAULT_READ_LINES = 500

# How many processes the tenant's user may have at once. Bounds a fork bomb, and
# with it how long `tenancy.kill_processes` can take to finish one off.
MAX_PROCESSES = 256

# The header the chat app's workspace token arrives in. A header rather than a
# body field so it never ends up in anything that logs a payload.
TOKEN_HEADER = "X-Workspace-Token"

# How long a cold landing may spend reinstalling what the workspace's manifest
# says it had. Generous, because it is paid once per instance and the alternative
# is an ImportError the model has to diagnose; bounded, because a wedged resolve
# must not eat the command's own budget.
RESTORE_TIMEOUT_SECONDS = 120


@app.before_request
def _limit_web_service():
    if WEB_ONLY and request.endpoint not in {"health", "fetch", "browse"}:
        abort(404)


def _limits() -> None:
    """
    Resource limits applied to the child process before it execs.

    CPU seconds and file size, not address space: polars and pyarrow map large
    regions and an RLIMIT_AS low enough to be useful breaks them outright. The
    wall-clock timeout is the backstop for anything these miss.
    """
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (workspace.MAX_WORKSPACE_BYTES,) * 2)
    resource.setrlimit(resource.RLIMIT_NPROC, (MAX_PROCESSES, MAX_PROCESSES))


def _truncate(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text, False
    half = MAX_OUTPUT_CHARS // 2
    return (
        f"{text[:half]}\n\n[... {len(text) - MAX_OUTPUT_CHARS:,} characters omitted ...]\n\n"
        f"{text[-half:]}",
        True,
    )


def _environment(root: Path) -> dict[str, str]:
    """
    The environment a model-authored command runs in.

    Everything here beyond PATH and HOME exists so that installing a package
    works the way the model expects it to. Before these were set, all three
    spellings failed, and two of them failed *silently* (research/0024):

    * `uv` was not in the image at all - `command not found`.
    * `pip install x` reported success. `python` on PATH is `/srv/.venv/bin/python`
      and system pip cannot write to its own prefix as a non-root user, so the
      package went to `~/.local`, which a venv ignores. The install printed
      "Successfully installed" and the very next `import x` raised
      ModuleNotFoundError.
    * `~/.local` and `~/.cache` are inside the workspace, because HOME is, so a
      failed install also uploaded itself to GCS.

    `PIP_PYTHON` and `UV_PROJECT_ENVIRONMENT` are what point all three at the venv
    `python` actually runs - the tenant's own since research/0052, layered over the
    baked one (see `tenancy._create_venv`), so an install lasts as long as this
    workspace is resident and never reaches the next one.

    Note what is *not* here: `UV_LINK_MODE`. The cache and the venv are on the
    same filesystem, so uv hardlinks into the environment rather than copying,
    which is most of why a reinstall is quick.
    """
    venv = tenancy.VENV
    return {
        # The tenant's venv first, so what it installs wins; then the baked one,
        # whose `uv` and console scripts the tenant's does not have.
        "PATH": ":".join(
            [str(venv / "bin"), str(tenancy.BASE_VENV / "bin"), "/usr/local/bin:/usr/bin:/bin"]
        ),
        "HOME": str(root),
        "PYTHONUNBUFFERED": "1",
        "VIRTUAL_ENV": str(venv),
        # `uv add` and `uv sync` in the workspace; without this uv would build a
        # second venv inside the workspace and push it to GCS.
        "UV_PROJECT_ENVIRONMENT": str(venv),
        # Which project `uv add` records into, regardless of where the command
        # happens to be standing. Every command already starts in the workspace,
        # so this changes nothing about the normal case - it exists because a
        # model that `cd`s somewhere else first was silently losing the record:
        # `uv add` from `/tmp` installed correctly into the venv above and wrote
        # its dependency into `/tmp/pyproject.toml`, which is outside the
        # workspace and never reaches GCS. The packages then died with the
        # instance and `_restore` had nothing to put back. Seen live on
        # 2026-08-11.
        #
        # Pointing it at the root is not merely a repair, it is the only correct
        # target: `_restore` reads the root manifest and no other, so a
        # dependency recorded anywhere else can never be restored.
        "UV_PROJECT": str(root),
        "UV_CACHE_DIR": str(tenancy.CACHE / "uv"),
        # Every *other* tool's cache, by the same argument and found the same
        # way: matplotlib's font list turned up in a live workspace, because
        # `~/.cache` is the workspace whatever writes to it. uv and pip are named
        # individually above because neither reads XDG_CACHE_HOME.
        "XDG_CACHE_HOME": str(tenancy.CACHE),
        # `pip install` re-execs against this interpreter, so plain pip installs
        # where uv does. Measured, not assumed: `pip --python` as a flag has to
        # precede the subcommand, but the environment variable has no such rule.
        "PIP_PYTHON": str(venv / "bin" / "python"),
        "PIP_CACHE_DIR": str(tenancy.CACHE / "pip"),
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        # Deliberately nothing else. The parent's environment carries the
        # service's own configuration, and the model's code has no business
        # reading it.
    }


def _distributions() -> dict[str, str]:
    """
    What is installed in the tenant's venv right now, as name -> version.

    Read from `*.dist-info` directory names rather than by importing anything:
    this runs on either side of every command, so it has to be a directory
    listing and nothing more. Only the tenant's venv, which is also exactly
    where every install lands - the baked libraries are not counted as installs.
    """
    found: dict[str, str] = {}
    for site_packages in tenancy.VENV.glob("lib/python*/site-packages"):
        for entry in site_packages.glob("*.dist-info"):
            name, _, version = entry.name.removesuffix(".dist-info").rpartition("-")
            if name:
                found[name] = version
    return found


def _installed_since(before: dict[str, str]) -> list[str]:
    """
    Packages a command added or changed, as `name==version`.

    Diffing the venv rather than parsing the command is what makes this hold for
    every spelling - `uv add`, `uv pip install`, `pip install`, or a shell script
    the model wrote that does one of those - and it reports the dependencies that
    came along, which are as worth baking into the image as the direct ask.
    """
    after = _distributions()
    return sorted(
        f"{name}=={version}" for name, version in after.items() if before.get(name) != version
    )


def _restore(root: Path) -> list[str]:
    """
    Reinstall what the workspace's manifest says it had.

    Installs live in the instance's venv and the instance goes away, so without
    this the model's `uv add` silently stops being true somewhere between one
    turn and the next. What persists is the manifest - `pyproject.toml` and
    `uv.lock`, a couple of kilobytes - and `uv sync --inexact` puts the packages
    back from it, typically in seconds.

    `--inexact` is the load-bearing flag: a plain `uv sync` prunes anything not
    in the manifest from the tenant's venv. Best-effort by
    design - a failure here is reported alongside the command's own output, not
    instead of it.

    Only ever from *our* manifest, identified by `[tool.sandbox]`: a user who
    attaches a repository for review has a pyproject.toml too, and installing its
    dependencies because they uploaded it would be a surprise at best.
    """
    manifest = root / workspace.MANIFEST
    if not manifest.is_file():
        return []

    try:
        declared = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as exc:
        logger.info("Workspace manifest is unreadable, not restoring: %s", exc)
        return []

    if not declared.get("tool", {}).get("sandbox", {}).get("managed"):
        return []

    dependencies = declared.get("project", {}).get("dependencies") or []
    if not dependencies:
        return []

    before = _distributions()
    completed = subprocess.run(
        [str(tenancy.BASE_VENV / "bin" / "uv"), "sync", "--inexact", "--no-progress"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=RESTORE_TIMEOUT_SECONDS,
        env=_environment(root),
        **tenancy.run_as(),
    )
    if completed.returncode != 0:
        logger.warning("Restoring the workspace environment failed: %s", completed.stderr[-500:])
        return []

    restored = _installed_since(before)
    logger.info("Restored %d package(s) from the workspace manifest", len(restored))
    return restored


def _workspace_id() -> str:
    """
    Which workspace this call is for: a conversation's, or a project's.

    The chat app decides (research/0052); here it is only an identifier.
    """
    payload = request.get_json(silent=True) or {}
    return workspace._safe_id(payload.get("workspace_id") or "")


def _storage():
    """
    A storage client acting with the token this request carried.

    Refused without one when a bucket is configured: the service account has no
    access of its own, so there is nothing to fall back to - and falling back to
    it was the hole research/0052 closed.
    """
    if not workspace.BUCKET:
        return None
    token = request.headers.get(TOKEN_HEADER, "")
    if not token:
        raise ValueError("No workspace credentials were sent with this call.")
    return workspace.client_for(token)


def _land(refresh: bool) -> tuple[object, str, bool, list[str]]:
    """
    Make this call's workspace resident: (client, workspace id, cold, restored).

    The reinstall belongs to the landing, whichever endpoint caused it. It used
    to run only from /run, so a workspace that landed through a `write_file`
    never had its packages put back on that instance.
    """
    client = _storage()
    workspace_id = _workspace_id()
    cold = workspace.ensure(client, workspace_id, refresh=refresh)
    restored = _restore(tenancy.WORKSPACE) if cold else []
    return client, workspace_id, cold, restored


def _refresh_requested() -> bool:
    """
    Whether the caller wants the workspace re-read from GCS before this call.

    Set by the chat app on the first code tool call of a turn. It matters because
    the app writes the user's uploaded files straight into the bucket, and a warm
    instance would otherwise never look there again - see workspace.ensure.
    """
    payload = request.get_json(silent=True) or {}
    return bool(payload.get("refresh"))


@app.errorhandler(ValueError)
def _bad_value(exc: ValueError):
    """
    A refused path or an oversized workspace is a message for the model.

    Returned as 400 with the reason rather than a 500: these are outcomes the
    model can correct on the next call, and the chat app turns the body into the
    tool result it reads.
    """
    return jsonify({"error": str(exc)}), 400


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/run", methods=["POST"])
def run():
    """Run one shell command in the workspace."""
    payload = request.get_json(silent=True) or {}
    command = (payload.get("command") or "").strip()
    if not command:
        raise ValueError("No command was given.")

    timeout = min(int(payload.get("timeout") or DEFAULT_TIMEOUT_SECONDS), MAX_TIMEOUT_SECONDS)

    started = time.monotonic()
    client, workspace_id, cold, restored = _land(_refresh_requested())
    root = tenancy.WORKSPACE
    boot_ms = int((time.monotonic() - started) * 1000)

    before = _distributions()
    try:
        completed = subprocess.run(
            # `-c`, deliberately NOT `-lc`. A login shell sources /etc/profile,
            # which resets PATH to the system default and drops /srv/.venv/bin -
            # so `python` resolved to the base interpreter and every import of
            # polars failed with ModuleNotFoundError, while
            # /srv/.venv/bin/python worked. Found by running it on Cloud Run;
            # nothing local reproduces it, because the venv is only on PATH
            # inside the image. See research/0023.
            ["/bin/bash", "-c", command],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            preexec_fn=_limits,
            env=_environment(root),
            **tenancy.run_as(),
        )
        stdout, cut_out = _truncate(completed.stdout)
        stderr, cut_err = _truncate(completed.stderr)
        exit_code = completed.returncode
        timed_out = False
    except subprocess.TimeoutExpired:
        stdout, stderr, exit_code, timed_out = "", "", -1, True
        cut_out = cut_err = False

    # Before anything reads the workspace: a process the command left behind
    # could otherwise still be writing it, or still be running when the next
    # tenant lands.
    tenancy.kill_processes()

    # Read before the push: `uv add` edits pyproject.toml, and the manifest that
    # goes to GCS should be the one that matches what is now installed.
    installed = _installed_since(before)

    # Push whatever the command did before reporting it. A command that wrote a
    # file and then failed still wrote the file, and the next turn should see it.
    workspace.push(client, workspace_id)

    if installed:
        logger.info("Command installed %d package(s): %s", len(installed), ", ".join(installed))

    return jsonify(
        {
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "truncated": cut_out or cut_err,
            "cold": cold,
            "boot_ms": boot_ms,
            "duration_ms": int((time.monotonic() - started) * 1000),
            # What the command added to the venv, and what a cold landing had to
            # put back. The chat app counts the first and tells the model about
            # the second.
            "installed": installed,
            "restored": restored,
        }
    )


@app.route("/write", methods=["POST"])
def write():
    """Create or overwrite one file in the workspace."""
    payload = request.get_json(silent=True) or {}
    content = payload.get("content")
    if content is None:
        raise ValueError("No content was given.")

    client, workspace_id, cold, _ = _land(_refresh_requested())
    target = workspace.resolve(payload.get("path") or "")
    if target == tenancy.WORKSPACE.resolve():
        raise ValueError("A file needs a name.")
    tenancy.make_directories(target.parent)
    target.write_text(str(content), encoding="utf-8")
    tenancy.give(target)

    workspace.push(client, workspace_id)
    return jsonify({"bytes_written": target.stat().st_size, "cold": cold})


@app.route("/edit", methods=["POST"])
def edit():
    """
    Replace one exact piece of text in a file, so a small change is not a rewrite.

    The text must appear exactly once. Twice is refused rather than guessed at:
    the model can always add a line of context to say which one it meant, and
    changing the wrong one is a silent error in a file it will not read again.
    """
    payload = request.get_json(silent=True) or {}
    old = payload.get("old_string")
    new = payload.get("new_string")
    if not old:
        raise ValueError("No text to replace was given.")
    if new is None:
        raise ValueError("No replacement text was given.")

    client, workspace_id, cold, _ = _land(_refresh_requested())
    target = workspace.resolve(payload.get("path") or "")
    if not target.is_file():
        raise ValueError(f"No such file: {payload.get('path')!r}")

    # Strict: a file that is not UTF-8 text is not one this can edit safely, and
    # the decode error is a ValueError, which answers as a message for the model.
    text = target.read_text(encoding="utf-8")
    found = text.count(old)
    if found == 0:
        raise ValueError(
            "The text to replace is not in the file. Read the file and copy the text "
            "exactly, including its whitespace."
        )
    if found > 1:
        raise ValueError(
            f"The text to replace appears {found} times. Include more of the text around it "
            "so it appears once."
        )
    target.write_text(text.replace(old, str(new)), encoding="utf-8")

    workspace.push(client, workspace_id)
    return jsonify({"bytes_written": target.stat().st_size, "cold": cold})


@app.route("/read", methods=["POST"])
def read():
    """Read part of a file, by line range."""
    payload = request.get_json(silent=True) or {}
    offset = max(int(payload.get("offset") or 0), 0)
    limit = max(int(payload.get("limit") or DEFAULT_READ_LINES), 1)

    _, _, cold, _ = _land(_refresh_requested())
    target = workspace.resolve(payload.get("path") or "")
    if not target.is_file():
        raise ValueError(f"No such file: {payload.get('path')!r}")

    # errors="replace" so a file that is mostly text but has one bad byte is
    # still readable. The model can see the replacement characters and judge.
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    window = lines[offset : offset + limit]
    content, truncated = _truncate("\n".join(window))

    return jsonify(
        {
            "content": content,
            "total_lines": len(lines),
            "returned_lines": len(window),
            "offset": offset,
            "truncated": truncated or offset + limit < len(lines),
            "cold": cold,
        }
    )


@app.route("/list", methods=["POST"])
def listing():
    """List a directory in the workspace."""
    payload = request.get_json(silent=True) or {}

    _, _, cold, _ = _land(_refresh_requested())
    target = workspace.resolve(payload.get("path") or "")
    if not target.exists():
        raise ValueError(f"No such directory: {payload.get('path')!r}")

    root = tenancy.WORKSPACE.resolve()
    entries = []
    for child in sorted(target.iterdir() if target.is_dir() else [target]):
        entries.append(
            {
                "path": child.relative_to(root).as_posix(),
                "is_directory": child.is_dir(),
                "bytes": child.stat().st_size if child.is_file() else None,
            }
        )

    return jsonify({"entries": entries, "cold": cold})


@app.route("/fetch", methods=["POST"])
def fetch():
    """
    Fetch one web page and return its readable text.

    This is fetch_url's backend, moved here from the chat app so that the
    browser behind /browse lives beside it and the chat app stays light
    (research/0028). No conversation is involved: the URL comes from the model,
    the extraction happens here, and the whole result is the prose the model
    reads.
    """
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not url:
        raise ValueError("No URL was given.")
    result = fetch_page(url)
    # `status` is data the chat app needs, not prose: it is what its per-turn
    # memory uses to stop re-asking a host that has already refused us. An older
    # chat app simply ignores the extra field.
    return jsonify({"result": result.text, "status": result.status, "url": result.url})


@app.route("/browse", methods=["POST"])
def browse():
    """
    Render one page in a browser and return its readable text.

    The browser (camoufox) is launched, used for this one page, and closed
    before the call returns - see browse.py for why that is the only mode that
    survives scale-to-zero (research/0013, 0028).
    """
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not url:
        raise ValueError("No URL was given.")
    result = browse_page(url)
    return jsonify({"result": result.text, "status": result.status, "url": result.url})


@app.route("/render", methods=["POST"])
def render():
    """
    Open one dashboard in a browser and report its errors, with a screenshot.

    For the chat app's `check_dashboard` (research/0060). The page arrives whole,
    with the static files it loads, so no workspace and no network is involved.
    """
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    html = payload.get("html")
    if not url or html is None:
        raise ValueError("No page was given.")
    return jsonify(
        render_page(url, str(html), str(payload.get("csp") or ""), payload.get("assets") or {})
    )
