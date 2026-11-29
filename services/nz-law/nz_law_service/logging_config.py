"""The one place logging is configured."""

import logging
import sys

from nz_law_service.constants import LOG_LEVEL


def configure_logging() -> None:
    """Logs to stdout, where Cloud Run collects them; chatty client libraries turned down."""
    logging.basicConfig(
        level=LOG_LEVEL,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )
    for noisy in ("google", "urllib3", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
