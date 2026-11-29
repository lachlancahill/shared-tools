"""
Firestore client.

Authenticates with Application Default Credentials. On Cloud Run that is the
instance's own service account, so no credentials file ships with the app -
which is what removed the committed admin key from the repo.

Locally, run `gcloud auth application-default login` once.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from chat_kit import lazy
from chat_kit.constants import FIRESTORE_DATABASE, GOOGLE_CLOUD_PROJECT

if TYPE_CHECKING:
    from google.cloud import firestore


@lru_cache(maxsize=1)
def get_db() -> firestore.Client:
    """
    Return the shared Firestore client.

    Cached because constructing a client opens a gRPC channel, and on Cloud Run
    with scale-to-zero that cost lands on the cold-start path.

    `database` is named explicitly, and has to be: the project has no
    "(default)" database at all any more. That one was in australia-southeast1
    while the services are in us-central1, so every read crossed the Pacific;
    the data moved to us-central1 and the old database was deleted. An
    unnamed client fails outright now. See FIRESTORE_DATABASE and research/0036.
    """
    return lazy.firestore.Client(project=GOOGLE_CLOUD_PROJECT, database=FIRESTORE_DATABASE)
