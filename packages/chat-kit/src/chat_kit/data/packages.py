"""
Which libraries the models install, counted.

The sandbox image bakes a fixed set of libraries and the model may install
anything else it needs at runtime (research/0024). That leaves one question worth
answering with numbers rather than taste: **which of those runtime installs
should be baked in instead?** A baked library costs image size and build time
once; a runtime install costs seconds on every instance that needs it, and fails
outright the day PyPI is unreachable.

So every install is counted here, and the admin console reads the counts. The
same argument as `suggestions` - the evidence for what to build next is generated
constantly and was being thrown away at the end of the turn.

Two counts per library, because they answer different questions:

* `count` - how many commands installed it at all, dependencies included. This is
  what predicts the cost of *not* baking it: numpy arriving as somebody else's
  dependency is downloaded just as often as numpy asked for by name.
* `direct_count` - how many of those named it in the command. This is what the
  models actually reach for, and it is the one to read when deciding what the
  environment is missing rather than what it is slow at.

Counted globally, not per user. The population being measured is the models'
habits, and the sandbox is one shared image; a per-user split would divide ~9,000
messages of signal into slices too thin to read.
"""

import logging
import re
from datetime import UTC, datetime
from typing import Any

from chat_kit.data.firestore import get_db
from chat_kit.lazy import firestore, google_exceptions

logger = logging.getLogger(__name__)

PACKAGE_INSTALLS = "package_installs"

# What one command may contribute. A `uv sync` of a large project can pull in
# hundreds of distributions, and writing a document per distribution would turn
# one tool call into a Firestore storm for a signal that is already clear from
# the first few dozen.
MAX_PER_COMMAND = 50


def _normalise(name: str) -> str:
    """
    A package name as PEP 503 compares them, and as a Firestore document id.

    `Flask`, `flask` and `typing_extensions` vs `typing-extensions` are the same
    library, and counting them as three would break the only thing this data is
    for. A document id also cannot contain `/`, which the normalised form cannot
    produce.
    """
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def record_installs(specifiers: list[str], command: str = "") -> None:
    """
    Count one command's installs.

    `specifiers` are `name==version` as the sandbox observed them - the diff of
    its virtual environment, so this holds however the install was spelled.

    `command` is what the model ran, and it is only used to tell a library that
    was asked for from one that came along as a dependency. A substring test is
    the right amount of cleverness here: the alternative is parsing `uv add`,
    `uv pip install`, `pip install` and a shell script that wraps one of them,
    and a wrong parse silently miscounts rather than failing.
    """
    haystack = command.lower()
    for specifier in specifiers[:MAX_PER_COMMAND]:
        name, _, version = specifier.partition("==")
        if not name:
            continue
        _record_one(name, version, direct=_normalise(name) in _normalise(haystack))


def _record_one(name: str, version: str, direct: bool) -> None:
    """
    Add one library to the tally, creating its row the first time it is seen.

    `update` first and create on NotFound, rather than `set(merge=True)`:
    `first_seen` is only true if it is written once, and merge would overwrite it
    on every install. The extra round trip is paid once per library, ever.

    Failures are logged and swallowed. This is bookkeeping attached to a tool
    call the user is watching stream; losing a count is a nuisance, and turning a
    successful `pip install` into a failed tool result over one is not.
    """
    now = datetime.now(UTC)
    document = get_db().collection(PACKAGE_INSTALLS).document(_normalise(name))
    try:
        document.update(
            {
                "count": firestore.Increment(1),
                "direct_count": firestore.Increment(1 if direct else 0),
                "last_version": version,
                "last_seen": now,
            }
        )
    except google_exceptions.NotFound:
        document.set(
            {
                "name": _normalise(name),
                "count": 1,
                "direct_count": 1 if direct else 0,
                "last_version": version,
                "first_seen": now,
                "last_seen": now,
            }
        )
    except google_exceptions.GoogleAPIError as exc:
        logger.warning("Could not count the install of %s: %s", name, exc)


def list_all() -> list[dict[str, Any]]:
    """Every library ever installed, for the admin console to rank."""
    return [
        {"name": document.id, **document.to_dict()}
        for document in get_db().collection(PACKAGE_INSTALLS).stream()
    ]
