"""
The tools that reach the code execution service.

Several rather than one, and the split is deliberate. `run_command` alone could
do all of it - `cat`, `ls`, a heredoc, `sed` - but the rest are worse through a
shell than through a tool of their own:

* **Writing a file through bash means escaping it into a heredoc**, which is a
  real and frequent failure mode for content containing quotes, backslashes or
  a line that happens to be the delimiter.
* **Reading needs `offset` and `limit`.** That is what stops a large file
  re-entering the context whole, and it is the difference between the workspace
  being useful and it being a slower way to blow the context window.
* **Listing is the commonest question** and does not deserve a shell round trip.
* **A small change should not be a rewrite.** Without `edit_file`, changing one
  line of a 300-line page meant sending all 300 again as `write_file`
  arguments, paid for at output prices, every time (research/0060). `sed`
  could do it, with every quoting hazard of the heredoc above.

Every result is prose the model reads, including the failures. A command that
exits non-zero, times out, or touches a path outside the workspace is an
ordinary outcome it can correct on the next call - the same rule the rest of the
tool layer follows (research/0012).
"""

import logging

from chat_kit import constants
from chat_kit.data import packages
from chat_kit.sandbox import SandboxUnavailable, call
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

RUN_COMMAND_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "The shell command to run, from the root of the workspace.",
        },
        "timeout": {
            "type": "integer",
            "description": (
                f"Seconds to allow, up to {constants.SANDBOX_MAX_TIMEOUT_SECONDS}. "
                f"Defaults to {constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS}."
            ),
        },
    },
    "required": ["command"],
}

WRITE_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Path relative to the workspace root."},
        "content": {"type": "string", "description": "The complete contents of the file."},
    },
    "required": ["path", "content"],
}

READ_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Path relative to the workspace root."},
        "offset": {"type": "integer", "description": "First line to return, zero-based."},
        "limit": {"type": "integer", "description": "How many lines to return."},
    },
    "required": ["path"],
}

EDIT_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Path relative to the workspace root."},
        "old_string": {
            "type": "string",
            "description": (
                "Text in the file to replace, copied exactly, including whitespace. It must "
                "appear once - include more of the surrounding text if it appears more often."
            ),
        },
        "new_string": {"type": "string", "description": "The text to put in its place."},
    },
    "required": ["path", "old_string", "new_string"],
}

LIST_FILES_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Directory relative to the workspace root. Omit for the root itself.",
        }
    },
    "required": [],
}


def _unavailable(exc: SandboxUnavailable) -> str:
    """
    What the model is told when the service cannot be reached at all.

    Distinguished from a command that failed, because the right next move is
    different: there is no point retrying the same command, and the model should
    answer from what it has and say the environment was unavailable.
    """
    logger.warning("Code execution service unavailable: %s", exc)
    return (
        f"Error: the code execution environment is unavailable ({exc}). Do not retry it this "
        "turn - answer with what you have and say that you could not run code."
    )


def _payload(context: ToolContext, **fields) -> dict:
    """
    The fields every call to the sandbox carries, plus this call's own.

    `refresh` is taken once per turn (see ToolContext). It tells the service to
    re-read the workspace from GCS before running, which is what makes a file the
    user uploaded this turn visible to an instance that is already warm - and
    what stops that instance's next push, which mirrors deletions, from deleting
    the upload again. See research/0026.
    """
    return {
        "refresh": bool(context.refresh) and bool(context.refresh.pop()),
        **fields,
    }


def _count_installs(result: dict, command: str) -> None:
    """
    Tally anything the command installed, without letting the tally break it.

    The sandbox reports installs by diffing its own environment, so this catches
    `uv add`, `uv pip install`, `pip install` and a script that ran one of them.
    The counts decide which libraries get baked into the image (research/0024) -
    which makes this useful bookkeeping and never a reason to fail a tool call
    that has already succeeded, hence the bare except at this boundary.
    """
    installed = result.get("installed") or []
    if not installed:
        return
    try:
        packages.record_installs(installed, command)
    except Exception:
        logger.exception("Could not record installed packages: %s", installed)


def run_command(command: str, context: ToolContext, timeout: int | None = None) -> str:
    """Run one shell command in this conversation's workspace (or its project's)."""
    allowed = min(
        timeout or constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS,
        constants.SANDBOX_MAX_TIMEOUT_SECONDS,
    )
    try:
        result = call(
            "run",
            _payload(context, command=command, timeout=allowed),
            timeout=allowed,
            workspace_id=context.workspace_id,
        )
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    if result.get("timed_out"):
        return (
            f"The command was still running after {allowed} seconds and was stopped. Anything "
            "it had already written to disk is kept. Try a smaller piece of work, or pass a "
            "larger timeout."
        )

    _count_installs(result, command)

    parts = [f"exit code {result['exit_code']}"]
    if result.get("restored"):
        # Told to the model, not hidden, because it explains a delay it just paid
        # for and because the alternative is discovering the gap as an
        # ImportError two commands later.
        parts.append(
            f"[the environment had been idle and was rebuilt from this workspace's "
            f"pyproject.toml: {', '.join(result['restored'])}]"
        )
    if result.get("stdout"):
        parts.append(f"stdout:\n{result['stdout']}")
    if result.get("stderr"):
        parts.append(f"stderr:\n{result['stderr']}")
    if result.get("truncated"):
        parts.append(
            "[output was truncated in the middle - redirect to a file if you need all of it]"
        )
    if not result.get("stdout") and not result.get("stderr"):
        parts.append("(the command produced no output)")

    return "\n\n".join(parts)


def write_file(path: str, content: str, context: ToolContext) -> str:
    """Create or overwrite a file in the workspace."""
    try:
        result = call(
            "write",
            _payload(context, path=path, content=content),
            timeout=constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS,
            workspace_id=context.workspace_id,
        )
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")
    return f"Wrote {result['bytes_written']:,} bytes to {path}."


def edit_file(path: str, old_string: str, new_string: str, context: ToolContext) -> str:
    """Replace one exact piece of text in a workspace file."""
    try:
        result = call(
            "edit",
            _payload(context, path=path, old_string=old_string, new_string=new_string),
            timeout=constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS,
            workspace_id=context.workspace_id,
        )
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")
    return f"Edited {path}; it is now {result['bytes_written']:,} bytes."


def read_file(path: str, context: ToolContext, offset: int = 0, limit: int = 500) -> str:
    """Read part of a file from the workspace."""
    try:
        result = call(
            "read",
            _payload(context, path=path, offset=offset, limit=limit),
            timeout=constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS,
            workspace_id=context.workspace_id,
        )
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    header = (
        f"{path}: lines {result['offset']}-{result['offset'] + result['returned_lines']} "
        f"of {result['total_lines']}"
    )
    return f"{header}\n\n{result['content']}"


def list_files(context: ToolContext, path: str = "") -> str:
    """List a directory in the workspace."""
    try:
        result = call(
            "list",
            _payload(context, path=path),
            timeout=constants.SANDBOX_DEFAULT_TIMEOUT_SECONDS,
            workspace_id=context.workspace_id,
        )
    except SandboxUnavailable as exc:
        return context.fail(_unavailable(exc))

    if "error" in result:
        return context.fail(f"Error: {result['error']}")

    entries = result["entries"]
    if not entries:
        return f"{path or '.'} is empty."

    lines = [
        f"{entry['path']}/"
        if entry["is_directory"]
        else f"{entry['path']}  {entry['bytes']:,} bytes"
        for entry in entries
    ]
    return "\n".join(lines)
