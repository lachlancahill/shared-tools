"""
`POST /fetch`: fetch one page and return its readable text.

Ported from the chat app's tools/fetch.py (research/0028): fetch_url now runs
on the tools service, where the browser behind /browse lives too, and where the
chat app has been shedding weight toward. The app keeps only a thin client that
calls this endpoint.

Two things are worth stating about running it here.

**The SSRF check is ported even though this container holds no credentials.**
The sandbox service account holds no grant on the workspace bucket, but a
model-chosen URL still must not be able to reach the metadata server or other
private endpoints.

**The note is a raw measurement, not a verdict.** A JavaScript shell, a
Cloudflare challenge, a consent wall and a paywall all arrive as a successful
HTTP 200 with little text, and cannot be told apart in code (research/0014) -
but a model reading the ratio can decide for itself whether it got the page or
got a wrapper around one.
"""

import io
import ipaddress
import logging
import socket
from typing import NamedTuple
from urllib.parse import urlparse, urlunparse

import httpx

logger = logging.getLogger(__name__)

# Enough for a slow page, short enough that the user is not left watching a
# stalled answer. The model can retry.
REQUEST_TIMEOUT_SECONDS = 15.0

# Read cap. Applied to the raw body before extraction, because the cost of a
# hostile 2 GB response is paid in memory long before it is paid in tokens.
MAX_RESPONSE_BYTES = 5_000_000

# Redirects are followed by hand so each hop can be re-validated. Chains longer
# than this are either a loop or an attempt to exhaust the check.
MAX_REDIRECTS = 5

# How much extracted text goes back to the model. A long article is worth
# reading; a whole book is worth a large bill.
MAX_EXTRACTED_CHARS = 50_000

# How many PDF pages are read, the same property of the format that limits the
# chat app's own upload extractor (chat_kit/attachments.py in shared-tools).
MAX_PDF_PAGES = 50

PDF_MAGIC = b"%PDF-"


class PageResult(NamedTuple):
    """
    One page read, as prose for the model plus the status the server gave us.

    The status is carried separately because the *app* needs it as data, not as
    prose: a host that answers 403 will answer 403 to the next path too, and the
    chat app's per-turn memory (chat_kit/tools/web_memory.py in shared-tools) stops the model
    paying for that discovery twice. Parsing it back out of the note would work
    right up until the note was reworded.

    `None` means no server ever answered - a DNS failure, a refused URL, a
    timeout. Those say nothing about the host's policy toward us, so they are
    deliberately not remembered as refusals.
    """

    text: str
    status: int | None
    # Where the page was read from, after redirects, or "" when nothing was read.
    # The chat app marks an answer's links by it (research/0075, D18).
    url: str = ""


# Some sites serve a block page to anything that looks automated. Presenting as
# a normal browser is not evasion of a security control, just a request that
# gets a useful answer.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class UnsafeURLError(Exception):
    """The URL points somewhere this service must not fetch from."""


def _assert_safe_url(url: str) -> None:
    """
    Reject anything that is not a public-internet HTTP(S) address.

    The address is resolved before the request is made, and every resolved
    address must be public. That is what closes the interesting hole: a
    hostname the attacker controls can point at 169.254.169.254 (the GCE
    metadata server, which would hand out this service's access token) or at
    anything else inside the VPC, and none of that is visible from the URL text.
    """
    parts = urlparse(url)

    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Only http and https URLs can be fetched, not {parts.scheme!r}.")

    hostname = parts.hostname
    if not hostname:
        raise UnsafeURLError("URL has no hostname.")

    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        resolved = socket.getaddrinfo(hostname, port)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Could not resolve {hostname!r}.") from exc

    for info in resolved:
        address = ipaddress.ip_address(info[4][0])
        # `is_global` is the inverse of every range we care about at once -
        # loopback, private, link-local, multicast, reserved - so it cannot be
        # left incomplete the way an explicit blocklist can.
        if not address.is_global:
            raise UnsafeURLError(
                f"{hostname!r} resolves to the non-public address {address}, which "
                f"cannot be fetched."
            )


def _get_with_validated_redirects(client: httpx.Client, url: str) -> tuple[httpx.Response, bytes]:
    """
    GET a URL, re-validating the destination at every redirect.

    httpx would follow redirects itself, but then only the first hop would have
    been checked - and a redirect to the metadata server is the obvious way past
    a check that only looks at the URL the model supplied.
    """
    for _ in range(MAX_REDIRECTS + 1):
        _assert_safe_url(url)
        with client.stream("GET", url) as response:
            location = response.headers.get("location")
            if response.is_redirect and location:
                url = str(response.url.join(location))
                logger.info("fetch following redirect to %s", url)
                continue
            raw = bytearray()
            if response.status_code < 400:
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    raw.extend(chunk[: MAX_RESPONSE_BYTES - len(raw)])
                    if len(raw) >= MAX_RESPONSE_BYTES:
                        break
            return response, bytes(raw)

    raise UnsafeURLError(f"More than {MAX_REDIRECTS} redirects.")


def _looks_like_pdf(raw: bytes, content_type: str) -> bool:
    """
    Decide whether the body is a PDF.

    The magic bytes are checked as well as the header because plenty of servers
    hand a PDF over as `application/octet-stream`, or as `text/html` with the
    real type only in the Content-Disposition - and a PDF run through an HTML
    extractor comes back as a couple of hundred characters of nothing, which
    reads exactly like a JavaScript shell and sends the model off retrying.
    """
    return content_type.startswith("application/pdf") or raw.startswith(PDF_MAGIC)


def _extract_html(html: str) -> str:
    """Pull the readable article text out of a page, dropping the boilerplate."""
    # Lazy on purpose: trafilatura pulls in lxml, and this service's cold start
    # is already long. A call that never fetches should not pay for it.
    import trafilatura

    return trafilatura.extract(html, include_links=True, include_tables=True) or ""


def _extract_pdf(raw: bytes) -> str:
    """Pull the text out of a PDF, up to MAX_PDF_PAGES."""
    # Lazy for the same cold-start reason as _extract_html.
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    pages = reader.pages[:MAX_PDF_PAGES]
    text = "\n\n".join(page.extract_text() or "" for page in pages)

    if len(reader.pages) > MAX_PDF_PAGES:
        text += f"\n\n[read {MAX_PDF_PAGES} of {len(reader.pages)} pages]"
    return text


def fetch(url: str) -> PageResult:
    """
    The full prose result handed to the model, errors included, plus the status.

    The note is deliberately a raw measurement rather than a verdict - see the
    module docstring. A page that yields almost nothing is worth describing as
    such so the model can choose its next move (retry elsewhere, or say the page
    is a shell) instead of reporting an empty page.
    """
    url = urlunparse(urlparse(url.strip()))

    try:
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            response, raw = _get_with_validated_redirects(client, url)
    except UnsafeURLError as exc:
        return PageResult(f"Error: {exc}", None)
    except httpx.RequestError as exc:
        return PageResult(f"Error: could not fetch {url!r}: {exc.__class__.__name__}: {exc}", None)

    if response.status_code >= 400:
        return PageResult(
            f"Error: {url} returned HTTP {response.status_code} ({response.reason_phrase}).",
            response.status_code,
        )

    content_type = response.headers.get("content-type", "").lower()
    is_pdf = _looks_like_pdf(raw, content_type)

    try:
        if is_pdf:
            text = _extract_pdf(raw)
        else:
            text = _extract_html(raw.decode(response.encoding or "utf-8", errors="replace"))
    except Exception as exc:
        logger.warning("Extraction failed for %s: %s", response.url, exc.__class__.__name__)
        return PageResult(
            f"Error: could not extract text from {response.url}: {exc.__class__.__name__}.",
            response.status_code,
        )

    text = text.strip()

    note = (
        f"Fetched {response.url} - extracted {len(text)} characters of text "
        f"from {len(raw) / 1000:.0f} KB of {'PDF' if is_pdf else 'HTML'}."
    )
    logger.info("fetch: %s", note)

    if not text:
        # The two formats fail for different reasons, and the model's next move
        # differs accordingly: an empty HTML page is worth retrying elsewhere,
        # an empty PDF is a scan and no amount of retrying will fix it.
        reason = (
            "The PDF has no text layer, which usually means it is a scan of a printed "
            "document. Fetching it again will not help."
            if is_pdf
            else "The page may render its content with JavaScript, or may be showing a "
            "block, consent or login screen."
        )
        return PageResult(
            f"{note}\n\nNo readable text could be extracted. {reason}", response.status_code
        )

    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS] + "\n\n[truncated]"

    return PageResult(f"{note}\n\n{text}", response.status_code, str(response.url))
