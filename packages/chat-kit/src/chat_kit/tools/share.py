"""
Handing a file from the workspace to the user.

The workspace is private to the model: the user cannot see it, cannot list it,
and has no way to know a file exists there. This tool is what makes one visible -
it puts a download card in the conversation, and the card links at the route in
routes/chat.py that streams the object back out of GCS.

Two decisions worth keeping:

**It takes a path, not content.** Sharing content directly would mean the model
generating the whole file as tool arguments - bounded by the output window, paid
for at completion rates, and a duplicate of `write_file`, which exists precisely
because writing a file through a shell heredoc is a bad idea. So the model writes
the file first and shares the path, which also means anything `run_command`
produced (a converted document, a chart, a spreadsheet polars wrote) can be
shared without ever passing through the context.

**The check is against GCS, not the sandbox.** The sandbox pushes the workspace
after every command that wrote, so GCS already holds the file by the time this
runs - and asking storage rather than the service means sharing works even when
the sandbox has scaled back to zero, with no cold start.

**A dashboard is shared the same way, and shown rather than downloaded.** A path
that is `dashboards/<name>.html` becomes a `dashboard` segment, which the
timeline draws as the live page in a frame; every other file, HTML included, is
still a download (research/0060).

See research/0025.
"""

import logging
import posixpath

from chat_kit import constants, dashboards, workspace_files
from chat_kit.tools.context import ToolContext

logger = logging.getLogger(__name__)

SHARE_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path of an existing file in the workspace, relative to its root.",
        },
        "description": {
            "type": "string",
            "description": "One short line saying what the file is, shown next to the download.",
        },
    },
    "required": ["path"],
}


def share_file(path: str, context: ToolContext, description: str = "") -> str:
    """Give the user a download link to a file already written in the workspace."""
    try:
        blob = workspace_files.get(context.workspace_id, path)
    except ValueError as exc:
        return context.fail(f"Error: {exc}")

    if blob is None:
        # The likeliest cause by far is that the file was never written, so say
        # what to do rather than only what went wrong. The second likeliest is a
        # path relative to somewhere other than the workspace root, which
        # `list_files` settles.
        return context.fail(
            f"Error: there is no file at {path!r} in the workspace. Write it first, then "
            "share it - or call list_files to check the path."
        )

    dashboard = dashboards.name_of(path)
    if dashboard is not None:
        context.shared.append(
            {
                "type": "dashboard",
                "name": dashboard,
                "path": dashboards.page_path(dashboard),
                "description": description.strip(),
            }
        )
        logger.info("Shared dashboard %s from workspace %s", dashboard, context.workspace_id)
        return (
            f"Shared the dashboard {dashboard}. It is shown live in the conversation, and the "
            "user can open it full screen. Say what it lets them explore and what it assumes; "
            "do not paste its code. It always shows the file as it is now, so after changing "
            "it, share it again to put it in front of the user where they are reading."
        )

    name = posixpath.basename(path)
    context.shared.append(
        {
            "type": "file",
            "name": name,
            "path": path,
            "bytes": blob.size or 0,
            "description": description.strip(),
        }
    )
    logger.info("Shared %s (%s bytes) from workspace %s", name, blob.size, context.workspace_id)

    shared = (
        f"Shared {name} ({blob.size:,} bytes) with the user. It is now a download in the "
        "conversation, so describe it in your answer rather than pasting its contents."
    )
    if name.lower().endswith(".html"):
        # The likeliest reason for sharing a page as a download is not knowing a
        # dashboard can be shown instead, so say how once, where it would be used.
        shared += (
            f" An HTML file is only shown as a live page when it is "
            f"{constants.DASHBOARD_FOLDER}/<name>.html - load the `dashboards` skill for how."
        )
    return shared
