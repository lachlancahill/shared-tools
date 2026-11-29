"""
Static files: content-hashed URLs, compression, and the module list of a page.

Static assets are served by Flask itself, so on a cold start every one of them
is a Python request competing for the same instance that is still starting up -
see research/0010. Caching them in the browser for a year removes that entire
class of request on every visit after the first.

A year-long cache is only safe if the URL changes when the file does, so
`url_for('static', ...)` and `url_for('chat_ui', ...)` get a `?v=<hash>`
parameter appended automatically. The hash is of the file's contents, which
means a deploy that does not touch an asset keeps its cached copy.

Two folders are served this way: the app's own `static/` at `/static/`, and the
`chat-ui` package's at `/chat-ui/` (research/0078). A page's modules come from
both, and the import map covers both.
"""

import gzip
import hashlib
import logging
import posixpath
import re
from functools import cache
from pathlib import Path

from flask import Response, request

logger = logging.getLogger(__name__)

# Files are baked into the image and never change while the process runs, so
# each digest and each compressed copy is computed at most once per instance.
_digests: dict[str, str] = {}
_compressed: dict[str, bytes] = {}

# What is worth compressing. Fonts and images already are.
_COMPRESSIBLE = frozenset(
    {"text/css", "text/javascript", "application/javascript", "image/svg+xml", "application/json"}
)
# Under this the header costs as much as the saving.
_MIN_COMPRESS_BYTES = 1000

# A comment that has its lines to itself. Only those: telling one that shares a
# line with code from a string that looks like one would need a parser.
_WHOLE_LINE_COMMENT = re.compile(
    r"^[ \t]*(?://[^\n]*|/\*(?:[^*]|\*(?!/))*\*/[ \t]*)$", re.MULTILINE
)

# A module's imports, as written: relative (`./x.js`, `../vendor/x.js`) or from the
# root of the site (`/chat-ui/x.js`).
_STATIC_IMPORT = re.compile(
    r"^(?:import|export)\b(?:[^;']*?from)? '((?:\.\.?/|/)[\w./-]+\.js)';", re.MULTILINE
)
_LAZY_IMPORT = re.compile(r"\bimport\('((?:\.\.?/|/)[\w./-]+\.js)'\)")


def static_digest(folder: Path, filename: str) -> str | None:
    """
    Return a short content hash for one file in a served folder, or None if unreadable.

    A missing file is not worth failing a page render over: the asset request
    will 404 on its own and say so far more clearly than a 500 here would.
    """
    path = folder / filename
    cached = _digests.get(str(path))
    if cached is not None:
        return cached

    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:8]
    except OSError:
        logger.warning("No digest for static file %s - serving it uncached", path)
        return None

    _digests[str(path)] = digest
    return digest


@cache
def page_modules(
    roots: tuple[tuple[str, Path], ...], entry: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """
    The modules `entry` needs, as (loaded with it, loaded on first use).

    `roots` says where each served folder is: (URL prefix, folder) pairs. `entry`
    and the answer are URL paths (`/static/js/app.js`, `/chat-ui/messages.js`).
    Both lists go in the page's import map, which is what turns an import into
    the hashed URL. Only the first are preloaded: a module behind `import()` is
    there precisely so that most visits never fetch it. Read from the source
    rather than listed by hand, because a list kept by hand fails silently: the
    browser fetches the module twice.
    """

    def source(url: str) -> str:
        for prefix, folder in roots:
            if url.startswith(prefix):
                return (folder / url.removeprefix(prefix)).read_text()
        raise ValueError(f"{url} is imported but is in no served folder")

    def resolve(url: str, spec: str) -> str:
        return (
            spec
            if spec.startswith("/")
            else posixpath.normpath(posixpath.join(posixpath.dirname(url), spec))
        )

    loaded: set[str] = set()
    lazy: set[str] = set()
    pending = [entry]
    while pending:
        url = pending.pop()
        text = source(url)
        for spec in _STATIC_IMPORT.findall(text):
            target = resolve(url, spec)
            if target not in loaded:
                loaded.add(target)
                pending.append(target)
        lazy.update(resolve(url, spec) for spec in _LAZY_IMPORT.findall(text))
    return tuple(sorted(loaded)), tuple(sorted(lazy - loaded))


def without_comments(source: bytes) -> bytes:
    """
    Our own script or stylesheet with its comments blanked and its lines kept.

    This code explains itself at length, which is most of its compressed size and
    nothing to a browser. Lines are kept so an error still names the right one.
    """
    return _WHOLE_LINE_COMMENT.sub(
        lambda match: "\n" * match.group(0).count("\n"), source.decode("utf-8")
    ).encode("utf-8")


def compress(response: Response) -> Response:
    """
    Gzip a static file or a JSON body, if the browser takes it.

    **Never the chat stream**, which must reach the browser frame by frame, and
    never a page: those carry the CSRF token, which compression beside anything
    an attacker can influence would leak.
    """
    if (
        response.status_code != 200
        or response.mimetype not in _COMPRESSIBLE
        or "Content-Encoding" in response.headers
        or "gzip" not in request.accept_encodings
        or "Range" in request.headers
    ):
        return response

    if request.endpoint in ("static", "chat_ui"):
        filename = request.view_args["filename"]
        key = f"{request.path}?{response.headers.get('ETag')}"
        body = _compressed.get(key)
        if body is None:
            response.direct_passthrough = False
            source = response.get_data()
            if filename.endswith((".js", ".css")) and not filename.startswith("vendor/"):
                source = without_comments(source)
            body = _compressed[key] = gzip.compress(source, 9, mtime=0)
        else:
            response.close()
        # Weak, because the bytes are no longer the ones the tag was made from.
        etag, _ = response.get_etag()
        if etag:
            response.set_etag(etag, weak=True)
    elif response.is_sequence and len(response.get_data()) >= _MIN_COMPRESS_BYTES:
        body = gzip.compress(response.get_data(), 5)
    else:
        return response

    response.direct_passthrough = False
    response.set_data(body)
    response.headers["Content-Encoding"] = "gzip"
    response.vary.add("Accept-Encoding")
    return response
