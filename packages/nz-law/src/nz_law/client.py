"""
The NZ law service's client (research/0008).

Apps no longer hold the New Zealand corpus; they call one service that does. Two
things here are not incidental:

**Authentication is IAM.** The service runs with `--no-allow-unauthenticated`, and
each call carries an OIDC identity token minted for its URL by the app's own
service account (as the kit's sandbox client does). Locally a person's credentials
usually cannot mint one; that is logged and the call goes without, which suits a
service run on localhost and is refused at Cloud Run's edge otherwise.

**Both sides name the API version.** A call says which version it speaks and the
service refuses any other, so an app and a service from different shared-tools
commits fail loudly rather than disagree about a shape.
"""

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

# Bump with any change to a request or response shape (research/0008 D3).
API_VERSION = "1"
VERSION_HEADER = "NZ-Law-API"
# A cold service loads its snapshot before answering (10–18 s), and a first semantic
# search was measured at up to 31 s on top (chat research/0062).
TIMEOUT = httpx.Timeout(120, connect=10)


@dataclass(frozen=True)
class ToolResult:
    """A tool's text for the model, the units it showed, and its charge in USD."""

    text: str
    unit_ids: list[str]
    cost: float


class VersionMismatch(RuntimeError):
    """The service speaks another API version: deploy both from one commit."""


def _identity_token(audience: str) -> str | None:
    """An OIDC token for the service's URL, or None where none can be minted (locally)."""
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token

    try:
        return id_token.fetch_id_token(Request(), audience)
    except GoogleAuthError as exc:
        logger.info("No identity token for the NZ law service (%s)", exc.__class__.__name__)
        return None


class NZLaw:
    """One service, by its base URL. Safe to share between threads."""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def tool(self, name: str, arguments: dict) -> ToolResult:
        """Run one NZ tool (`skill.TOOLS`, or the tutor's `nz_canon`) on the service."""
        body = self._request("POST", f"/v1/tools/{name}", json=arguments).json()
        return ToolResult(body["text"], body["unit_ids"], body["cost"])

    def check(self, messages: list[dict]) -> tuple[str, list[list[dict] | None]]:
        """
        Every answer's citations, checked against the NZ corpus: the snapshot checked
        against, and per message a list of citations (each `Citation`'s fields) or None.
        Each message needs `role` and `content`, and may carry `read_ids` and `stopped`.
        """
        keep = ("role", "content", "read_ids", "stopped")
        sent = [{k: m[k] for k in keep if k in m} for m in messages]
        body = self._request("POST", "/v1/check", json={"messages": sent}).json()
        return body["snapshot"], body["checked"]

    def case(self, case_id: str) -> dict | None:
        """A case's reader page data (`legal_corpus.views.case_view`), or None."""
        return self._view("/v1/case", {"case_id": case_id})

    def provision(self, statute_id: str, section: str) -> dict | None:
        """A provision's reader page data (`legal_corpus.views.provision_view`), or None."""
        return self._view("/v1/provision", {"statute_id": statute_id, "section": section})

    def _view(self, path: str, params: dict) -> dict | None:
        response = self._request("GET", path, params=params, missing_ok=True)
        return None if response.status_code == 404 else response.json()

    def _request(
        self, method: str, path: str, missing_ok: bool = False, **kwargs
    ) -> httpx.Response:
        headers = {VERSION_HEADER: API_VERSION}
        token = _identity_token(self.base_url)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = httpx.request(
            method, self.base_url + path, headers=headers, timeout=TIMEOUT, **kwargs
        )
        if response.status_code == 409:
            raise VersionMismatch(response.json()["error"])
        if not (missing_ok and response.status_code == 404):
            response.raise_for_status()
        return response
