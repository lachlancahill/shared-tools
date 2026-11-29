"""
Single place that configures logging for the whole application.
"""

import logging
import sys

from chat_kit.constants import LOG_LEVEL


def configure_logging() -> None:
    """
    Send structured-ish logs to stdout, which is where Cloud Run collects them.

    Called once from main.py before the app is created. Third-party loggers are
    turned down to WARNING because the Google and httpx clients are extremely
    chatty at INFO and drown out our own messages.
    """
    logging.basicConfig(
        level=LOG_LEVEL,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )
    for noisy in ("google", "urllib3", "httpx", "httpcore", "openai", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
