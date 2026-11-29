"""
Spending Lachlan's ChatGPT plan before the API key, for OpenAI's models
(research/0072).

The work is in the `chatgpt-plan` package (`../shared-tools`, its research/0005),
which every app of Lachlan's shares: a call goes to the plan first, and to the API
key when the plan cannot take it (not signed in, being refreshed by another
instance, or refused - over the plan's five-hour limit most of all). The user
never sees which and is charged the API's price either way; `Usage.plan_cost`
says how much of it the plan paid.

**Every user's OpenAI turns go to the plan**, not only Lachlan's (his decision,
2026-11-15). The limit is shared with his other apps, so a busy user here sends
all of them to their keys until it resets. That is the designed fallback.

This module only says where the one shared connection lives: a Firestore database
of its own, in a project that holds nothing else. It is not `chat-us`. The
runtime service account is granted that one database under an IAM condition.

Signing in is not done from this repo. The connection is one sign-in shared by
three apps, and running another replaces everyone's tokens: it is
`pipeline.sign_in_chatgpt` in the clinic app's repo, run only when the logs
say the connection is broken.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from chat_kit.constants import PLAN_DATABASE, PLAN_DOCUMENT, PLAN_PROJECT

if TYPE_CHECKING:
    # Deferred for the cold-start reason openai_client.py gives.
    import openai
    from chatgpt_plan.plan import Plan


@lru_cache(maxsize=1)
def connection() -> Plan:
    """This process's use of the shared connection, made on the first OpenAI call."""
    from chatgpt_plan.plan import Plan
    from google.cloud import firestore

    return Plan(firestore.Client(project=PLAN_PROJECT, database=PLAN_DATABASE), PLAN_DOCUMENT)


def open_responses(request: dict, api_client: openai.Client, timeout: float) -> tuple[object, bool]:
    """
    Start a streamed Responses call on the plan, or on the API key when it cannot be.

    Returns the event stream and whether the plan is paying. The request must
    stream: the plan refuses `stream=False`.
    """
    return connection().open_responses(request, api_client, timeout)
