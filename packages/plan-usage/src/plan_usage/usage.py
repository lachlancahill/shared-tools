"""
How much of each plan is used, asked of its vendor's own program (research/0025).

Claude Code and Codex each answer a request for the account's limits without calling a model,
so a reading spends nothing and does not start a 5-hour window. Both use the sign-in of
whoever runs this. Neither request is documented, so the parsers insist on the shape they were
written for and raise on anything else: a wrong guess here spends allowance somebody needs.
"""

import json
import logging
import subprocess
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

ANSWER_TIMEOUT_SECONDS = 60
FIVE_HOUR_MINUTES = 300
WEEKLY_MINUTES = 10080

# No model is asked, so these only keep the start quick and leave no session behind.
CLAUDE = [
    *("claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json"),
    *("--verbose", "--safe-mode", "--tools", "", "--strict-mcp-config"),
    "--no-session-persistence",
]
CODEX = ["codex", "app-server"]
# The id our one question carries, to tell its answer from everything else they print.
QUESTION_ID = "usage"


class UsageError(Exception):
    """A program did not report the limits in the shape we know."""


@dataclass(frozen=True)
class Window:
    used: float  # fraction; can pass 1.0 when usage runs over the limit
    resets_at: datetime | None  # aware, UTC. None for a window nobody has started


@dataclass(frozen=True)
class Usage:
    five_hour: Window
    weekly: Window

    def __str__(self) -> str:
        return f"5-hour {_described(self.five_hour)}, weekly {_described(self.weekly)}"


def read_claude(folder: Path) -> Usage:
    """The Claude plan's usage. `folder` is where Claude Code runs, which it may record."""
    requests = [
        {"type": "control_request", "request_id": "start", "request": {"subtype": "initialize"}},
        {
            "type": "control_request",
            "request_id": QUESTION_ID,
            # Its report on what the usage went on reads every local session: slow, not needed.
            "request": {"subtype": "get_usage", "skip_behaviors": True},
        },
    ]
    return parse_claude(
        _ask(CLAUDE, requests, folder, lambda m: m.get("response", {}).get("request_id"))
    )


def read_chatgpt(folder: Path) -> Usage:
    """The ChatGPT plan's usage. `folder` is where Codex runs."""
    client = {"name": "plan-usage", "version": "1"}
    requests = [
        {"id": "start", "method": "initialize", "params": {"clientInfo": client}},
        {"method": "initialized"},
        {
            "id": QUESTION_ID,
            "method": "account/rateLimits/read",
            "params": {"excludeResetCreditDetails": True},
        },
    ]
    return parse_chatgpt(_ask(CODEX, requests, folder, lambda m: m.get("id")))


def parse_claude(answer: dict) -> Usage:
    """Read a `get_usage` control response. `utilization` is a percentage here."""
    try:
        limits = answer["response"]["response"]["rate_limits"]
        return Usage(
            five_hour=_claude_window(limits["five_hour"]),
            weekly=_claude_window(limits["seven_day"]),
        )
    except (KeyError, TypeError) as error:
        raise UsageError(f"Claude Code reported no limits: {str(answer)[:500]}") from error


def parse_chatgpt(answer: dict) -> Usage:
    """Read an `account/rateLimits/read` response. Percentages, with each window's length."""
    try:
        limits = answer["result"]["rateLimits"]
        return Usage(
            five_hour=_chatgpt_window(limits["primary"], FIVE_HOUR_MINUTES),
            weekly=_chatgpt_window(limits["secondary"], WEEKLY_MINUTES),
        )
    except (KeyError, TypeError) as error:
        raise UsageError(f"Codex reported no limits: {str(answer)[:500]}") from error


def _claude_window(window: dict | None) -> Window:
    if window is None:
        return Window(0.0, None)
    resets_at = window["resets_at"]
    return Window(
        window["utilization"] / 100,
        datetime.fromisoformat(resets_at).astimezone(UTC) if resets_at else None,
    )


def _chatgpt_window(window: dict | None, minutes: int) -> Window:
    if window is None:
        return Window(0.0, None)
    if window["windowDurationMins"] != minutes:
        raise UsageError(f"A Codex window is {window['windowDurationMins']} min, not {minutes}")
    resets_at = window["resetsAt"]
    return Window(
        window["usedPercent"] / 100,
        datetime.fromtimestamp(resets_at, UTC) if resets_at else None,
    )


def _ask(command: list[str], requests: list[dict], folder: Path, id_of) -> dict:
    """
    Send JSON lines to a program and return its answer to the one with QUESTION_ID.

    Its input stays open until then, because both programs stop at the end of it.
    """
    folder.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        command,
        cwd=folder,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    # Reading blocks, so a program that says nothing is ended from outside.
    deadline = threading.Timer(ANSWER_TIMEOUT_SECONDS, process.kill)
    deadline.start()
    try:
        process.stdin.write("".join(json.dumps(request) + "\n" for request in requests))
        process.stdin.flush()
        for line in process.stdout:
            message = json.loads(line)
            if id_of(message) == QUESTION_ID:
                return message
        raise UsageError(f"{command[0]} ended without reporting its limits")
    finally:
        deadline.cancel()
        process.kill()
        process.communicate()


def _described(window: Window) -> str:
    if window.resets_at is None:
        return f"{window.used:.0%} (not started)"
    return f"{window.used:.0%} (resets {window.resets_at:%a %H:%M} UTC)"
