# The code execution service.
#
# Unlike the app image, this one is NOT built for a fast cold start - it is
# built to be useful once it is up. polars, pyarrow and the document libraries
# are large, and the service is deliberately allowed a long start because the
# chat app tells the model the environment is expensive and shows the user a
# booting state while it waits (research/0023). It also carries the browser
# behind /browse (research/0028), which is the bulk of its weight.
#
# It carries no secrets and no application credentials, and since research/0052
# its service account has no role on the workspace bucket either: each request
# brings a token for its own workspace. The service runs as root so that it can
# run the model's code as a different, unprivileged user - see tenancy.py.

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev


FROM python:3.13-slim

WORKDIR /srv

# Command-line tools the model can reasonably expect a shell to have, plus the
# shared libraries a Firefox-based browser needs to run headless. Kept as short
# as that allows: everything here is reachable by code the model wrote.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates file unzip \
        libasound2 libatk1.0-0 libatk-bridge2.0-0 libcairo2 libcups2 libdbus-1-3 \
        libdrm2 libgbm1 libglib2.0-0 libgtk-3-0 libnspr4 libnss3 libpango-1.0-0 \
        libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 \
        libxkbcommon0 libxrandr2 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# Model-authored code runs as this user, and owns nothing outside its home -
# where the one resident workspace, its venv and its caches live, and which is
# wiped whenever a different workspace lands (research/0052).
#
# The service and the baked venv are root's. Before 0052 both were copied with
# `--chown=sandbox` and the service ran as `sandbox` too, so the model's code
# could rewrite the libraries the next conversation would import.
RUN useradd --create-home --uid 1000 sandbox

COPY --from=builder /srv/.venv /srv/.venv
COPY app.py workspace.py tenancy.py fetch.py browse.py render.py ./

ENV PATH="/srv/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SANDBOX_USER=sandbox \
    SANDBOX_HOME=/home/sandbox \
    SANDBOX_BASE_VENV=/srv/.venv

# Pre-fetch the camoufox browser into root's cache, so the first
# /browse call does not download a ~1 GB browser over the wire while the user
# watches. This is the service's one deliberate piece of build-time weight; the
# image is streamed lazily by Cloud Run, so what it costs is build time and
# cold start, not per-request latency (research/0028).
RUN python -m camoufox fetch

EXPOSE 8080

# Two workers, because a request here is CPU-bound rather than blocked on a
# model the way the chat app's are - and `containerConcurrency: 1` means only
# one is ever in flight, so the second is headroom rather than parallelism.
#
# --timeout 0 for the same reason as the app: the per-command timeout in app.py
# is the real ceiling, and gunicorn killing a worker mid-command would lose the
# workspace push that follows it.
CMD exec gunicorn app:app \
    --bind :${PORT:-8080} \
    --workers 1 \
    --threads 2 \
    --timeout 0 \
    --access-logfile - \
    --error-logfile -
