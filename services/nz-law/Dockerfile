# The NZ law service (research/0008). Built from the shared-tools root, because it
# installs the workspace's own legal-corpus and nz-law at this commit:
#   gcloud builds submit --config services/nz-law/cloudbuild.yaml .
# (deploy.sh does this.)

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# uv reads every workspace member's pyproject to use the lock, so all of packages/
# comes in; only this service's dependencies are installed.
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY services/nz-law services/nz-law
RUN uv sync --frozen --no-dev --no-editable --package nz-law-service


FROM python:3.13-slim

WORKDIR /srv
RUN useradd --create-home --uid 1000 app
COPY --from=builder --chown=app:app /srv/.venv /srv/.venv
COPY --chown=app:app services/nz-law/main.py ./

ENV PATH="/srv/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8080

# One process holds one snapshot (about 1 GiB); threads share it. DuckDB queries run
# on a cursor per thread (legal_corpus.snapshot). --timeout 0: Cloud Run's request
# timeout is the ceiling, and the first request waits for the snapshot to load.
CMD exec gunicorn main:app --bind :${PORT:-8080} --workers 1 --threads 8 --timeout 0 \
    --access-logfile - --error-logfile -
