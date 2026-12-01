"""
The chat app's client for the code execution service.

Two things here are not incidental.

**Authentication is IAM, not a shared secret.** The sandbox service runs with
`--no-allow-unauthenticated`, and every call carries an OIDC identity token
minted for its URL. That means the service needs no key of its own to check, and
a key cannot leak from a container that never holds one - which matters more here
than usual, because the thing on the other end runs code the model wrote.

**The first call of a conversation is slow, and that is designed rather than
tolerated.** The service scales to zero and its image carries polars, pyarrow and
the document libraries, so a cold start is long. Three things follow: the read
timeout has to allow for a boot as well as a command, a connection refused during
start-up is retried rather than surfaced, and the caller is told whether the call
was cold so the UI can say "starting the environment" instead of appearing to
hang. See research/0023.

**A workspace call carries its own credentials** (research/0052). The sandbox's
service account holds no role on the workspace bucket; this module mints a token
that can touch one workspace's prefix and nothing else, and sends it with the
call. Code the model runs there can reach the metadata server, and before this
the token it found there could read every user's files.
"""

import logging
import threading
from datetime import UTC, datetime, timedelta

import httpx

from chat_kit import constants

logger = logging.getLogger(__name__)

# The header the sandbox reads the workspace token from.
TOKEN_HEADER = "X-Workspace-Token"

# How long a cached token must still have to run before it is reused. A command
# may take SANDBOX_MAX_TIMEOUT_SECONDS and then push, so a token closer than this
# to expiry is replaced rather than risked.
TOKEN_MIN_REMAINING = timedelta(minutes=10)

# Downscoped credentials per workspace, refreshed when close to expiry. Shared by
# the request threads of one worker, hence the lock; a token is only ever usable
# on its own workspace, so caching it widens nothing.
_tokens: dict[str, object] = {}
_tokens_lock = threading.Lock()
_source = None


class SandboxUnavailable(Exception):
    """The service could not be reached at all, as opposed to refusing the call."""


def _identity_token(audience: str) -> str | None:
    """
    An OIDC token for the sandbox service's URL, or None if one cannot be minted.

    Works on Cloud Run through the metadata server. Locally it usually cannot -
    a user's Application Default Credentials cannot mint an identity token for an
    arbitrary audience - which is fine and deliberate: local development points
    SANDBOX_BASE_URL at a service running on localhost, which wants no auth. A
    missing token is therefore logged and passed over rather than raised, and the
    service's own IAM check is what actually enforces this in production.
    """
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import id_token

        return id_token.fetch_id_token(Request(), audience)
    except Exception as exc:
        logger.info("No identity token for the sandbox service (%s)", exc.__class__.__name__)
        return None


def _access_boundary(workspace_id: str):
    """
    What a workspace token may do: anything to objects under its own prefix, and
    list that prefix. Nothing else in the bucket, and nothing outside it.

    The list condition is on the *requested prefix*, which is how a Credential
    Access Boundary expresses "may list this folder" - a list call names no
    object for `resource.name` to match.
    """
    from google.auth import downscoped

    bucket = constants.WORKSPACE_BUCKET
    prefix = f"workspaces/{workspace_id}/"
    expression = (
        f"resource.name.startsWith('projects/_/buckets/{bucket}/objects/{prefix}') || "
        f"api.getAttribute('storage.googleapis.com/objectListPrefix', '').startsWith('{prefix}')"
    )
    rule = downscoped.AccessBoundaryRule(
        available_resource=f"//storage.googleapis.com/projects/_/buckets/{bucket}",
        available_permissions=["inRole:roles/storage.objectAdmin"],
        availability_condition=downscoped.AvailabilityCondition(
            expression=expression, title="one workspace"
        ),
    )
    return downscoped.CredentialAccessBoundary(rules=[rule])


def workspace_token(workspace_id: str) -> str:
    """
    A short-lived token for one workspace, minted from the app's own credentials.

    Raises SandboxUnavailable when it cannot be minted: without it the sandbox
    can do nothing with the workspace, and the model should be told the
    environment is unavailable rather than see a storage error.
    """
    global _source
    try:
        import google.auth
        from google.auth import downscoped
        from google.auth.transport.requests import Request

        with _tokens_lock:
            if _source is None:
                _source, _ = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
            credentials = _tokens.get(workspace_id)
            if credentials is None:
                credentials = downscoped.Credentials(
                    source_credentials=_source,
                    credential_access_boundary=_access_boundary(workspace_id),
                )
                _tokens[workspace_id] = credentials
            expiry = credentials.expiry
            # google-auth keeps expiry as a naive UTC datetime.
            if (
                not credentials.token
                or expiry is None
                or expiry.replace(tzinfo=UTC) - datetime.now(UTC) < TOKEN_MIN_REMAINING
            ):
                credentials.refresh(Request())
            return credentials.token
    except Exception as exc:
        logger.exception("Could not mint a workspace token for %s", workspace_id)
        raise SandboxUnavailable("Could not obtain credentials for the workspace.") from exc


def call(endpoint: str, payload: dict, *, timeout: int, workspace_id: str | None = None) -> dict:
    """
    Make one call to the sandbox service and return its JSON body.

    `timeout` is the command's own budget; the read timeout adds the boot
    allowance on top, because Cloud Run holds the request open while an instance
    starts and the two are indistinguishable from here.

    A 400 is a *result*, not a failure: the service uses it for a refused path or
    an oversized workspace, which are outcomes the model should read and correct.
    Only an unreachable service raises.

    `workspace_id` is set for the calls that touch a workspace, and is what the
    token is minted for. /fetch and /browse touch none and carry none.
    """
    web = endpoint in {"fetch", "browse"}
    base_url = constants.WEB_TOOLS_BASE_URL if web else constants.SANDBOX_BASE_URL
    if not base_url:
        service = "web tools" if web else "code execution"
        raise SandboxUnavailable(f"No {service} service is configured.")

    headers = {}
    token = _identity_token(base_url)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if workspace_id is not None:
        payload = {**payload, "workspace_id": workspace_id}
        # No bucket means a local sandbox with nothing to sync, and no token to
        # mint for it.
        if constants.WORKSPACE_BUCKET:
            headers[TOKEN_HEADER] = workspace_token(workspace_id)

    read_timeout = timeout + constants.SANDBOX_BOOT_ALLOWANCE_SECONDS
    url = f"{base_url.rstrip('/')}/{endpoint}"

    # One retry, for the cold-start case only. An instance that is still booting
    # can refuse the connection outright; that is not a failure worth showing the
    # model, it is the environment starting.
    last: Exception | None = None
    for attempt in range(2):
        try:
            response = httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(read_timeout, connect=30.0),
            )
        except httpx.RequestError as exc:
            last = exc
            logger.info(
                "Sandbox call %s could not connect (attempt %d): %s", endpoint, attempt, exc
            )
            continue

        if response.status_code == 400:
            return {"error": response.json().get("error", "The request was refused.")}
        if response.status_code in (401, 403):
            raise SandboxUnavailable(
                "The chat service is not authorised to call the code execution service."
            )
        if response.status_code >= 500:
            last = httpx.HTTPStatusError(
                f"HTTP {response.status_code}", request=response.request, response=response
            )
            continue

        return response.json()

    raise SandboxUnavailable(f"The code execution service did not respond: {last}")
