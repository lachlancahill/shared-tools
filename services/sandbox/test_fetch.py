"""
The /fetch endpoint: SSRF validation, PDF detection and error shape.

These tests moved here from the chat app's suite when fetch_url moved onto this
service (research/0028). The SSRF checks matter here even though this container
holds no provider keys: its service account can still read the workspace
bucket, and the metadata server would hand that out to anything that could
reach it - so a model-chosen URL must never be able to.

Run with `uv run --directory services/sandbox pytest`.
"""

import httpx
import pytest

import fetch
from fetch import UnsafeURLError, _assert_safe_url, _looks_like_pdf


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "gopher://example.com",
    ],
)
def test_non_http_schemes_are_rejected(url):
    with pytest.raises(UnsafeURLError):
        _assert_safe_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://127.0.0.1/",
        "http://169.254.169.254/computeMetadata/v1/",  # the GCE metadata server
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://[::1]/",
    ],
)
def test_private_and_metadata_addresses_are_rejected(url):
    with pytest.raises(UnsafeURLError):
        _assert_safe_url(url)


def test_a_hostname_resolving_to_a_private_address_is_rejected(monkeypatch):
    """
    The check that actually matters. A public-looking hostname under the
    attacker's control can point anywhere, and nothing in the URL text says so -
    only resolving it first catches that.
    """
    monkeypatch.setattr(
        "fetch.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 80))],
    )

    with pytest.raises(UnsafeURLError, match="non-public"):
        _assert_safe_url("http://totally-innocent.example.com/")


def test_an_unsafe_url_becomes_an_error_result_not_an_exception(monkeypatch):
    """The route boundary turns a refusal into prose the model can act on."""
    monkeypatch.setattr(
        "fetch.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("10.0.0.1", 80))],
    )

    result = fetch.fetch("http://evil.example.com/")

    assert result.text.startswith("Error:")
    # Nothing answered, so nothing is known about the host's policy toward us.
    assert result.status is None


def test_pdf_is_detected_by_magic_bytes_when_the_header_lies():
    """
    Plenty of servers serve a PDF as octet-stream, or as text/html with the real
    type only in the Content-Disposition. Trusting the header alone sends the
    PDF through the HTML extractor, which returns a couple of hundred characters
    of nothing - indistinguishable from a JavaScript shell, so the model retries
    a page that was never going to work.
    """
    assert _looks_like_pdf(b"%PDF-1.7\n...", "application/octet-stream")
    assert _looks_like_pdf(b"%PDF-1.4\n...", "text/html; charset=utf-8")
    assert _looks_like_pdf(b"anything", "application/pdf")
    assert not _looks_like_pdf(b"<!doctype html>", "text/html; charset=utf-8")


def test_an_http_error_becomes_a_readable_result(monkeypatch):
    monkeypatch.setattr(
        fetch,
        "_get_with_validated_redirects",
        lambda client, url: (httpx.Response(404), b""),
    )

    result = fetch.fetch("https://gone.test/")

    assert result.text.startswith("Error:")
    assert "404" in result.text
    # Carried as data too, so the chat app's per-turn memory can read it - a 404
    # is not a refusal, but a 403 from the same path would be.
    assert result.status == 404


def test_response_is_not_drained_past_the_read_cap(monkeypatch):
    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield b"x" * (64 * 1024)
            pytest.fail("fetch read past the cap")

    monkeypatch.setattr(fetch, "_assert_safe_url", lambda url: None)
    monkeypatch.setattr(fetch, "MAX_RESPONSE_BYTES", 12)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Body()))
    with httpx.Client(transport=transport) as client:
        _, data = fetch._get_with_validated_redirects(client, "https://example.com")
    assert data == b"x" * 12
