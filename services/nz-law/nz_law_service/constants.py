"""The service's configuration. Where the corpus is comes from `legal_corpus.profile`."""

import os

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
# Semantic search embeds and reranks the query on DeepInfra; Cloud Run injects the key
# from this project's Secret Manager. Absent locally unless set, and then only semantic
# search fails.
DEEPINFRA_API_KEY = os.environ.get("DEEPINFRA_API_KEY", "")
# How often the snapshot `current.json` names is reloaded, so a weekly ingest reaches
# every app without a deploy.
REFRESH_SECONDS = 3600
