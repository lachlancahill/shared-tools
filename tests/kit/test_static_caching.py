"""
Static assets are cached for a year, which is only safe while the URL changes
with the file. These tests guard the two halves of that bargain, plus the CSP
nonce that lets the import map exist at all. See research/0010.
"""

import gzip
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Response

from chat_kit import constants
from chat_kit.static_assets import page_modules, static_digest, without_comments


@pytest.fixture
def logged_in(client):
    """Only index.html carries the import map, and it is behind login_required."""
    with patch("flask_login.utils._get_user") as get_user:
        user = get_user.return_value
        user.id = "u1"
        user.is_authenticated = True
        user.is_active = True
        user.is_anonymous = False
        user.get_id.return_value = "u1"
        user.last_model_id = None
        user.last_temperature = None
        user.last_system_prompt = None
        user.last_efforts = {}
        user.username = "lachlan"
        user.is_admin = False
        user.usage_cap = 10.0
        user.estimated_cost = 0.0
        user.usage_percentage = 0.0
        yield client


def test_static_urls_carry_a_content_hash(client):
    """A year-long cache with a stable URL would pin users to stale JavaScript."""
    body = client.get("/login").get_data(as_text=True)

    assert "core.css?v=" in body


def test_the_hash_follows_the_contents(tmp_path):
    original = tmp_path / "a.js"
    original.write_text("one")
    first = static_digest(tmp_path, "a.js")

    changed = tmp_path / "b.js"
    changed.write_text("two")

    assert first != static_digest(tmp_path, "b.js")


def test_a_missing_asset_does_not_break_the_page(tmp_path):
    """The 404 on the asset itself says far more than a 500 on the page would."""
    assert static_digest(tmp_path, "not-here.js") is None


def test_static_responses_are_cached_for_a_year(client):
    response = client.get("/static/core.css")

    assert f"max-age={constants.STATIC_CACHE_SECONDS}" in response.headers["Cache-Control"]


def test_a_host_bars_unversioned_import_is_revalidated(client):
    response = client.get("/static/js/page-state.js")
    assert response.cache_control.max_age == 0


def _nonce_of(response):
    body = response.get_data(as_text=True)
    return body.split('nonce="')[1].split('"')[0]


def test_the_import_map_nonce_matches_the_policy(logged_in):
    """
    The import map is inline, so it only runs because the policy names this
    exact nonce. If the two ever stop matching, the browser falls back to the
    unhashed module URLs and fetches every module twice.
    """
    response = logged_in.get("/")
    policy = response.headers["Content-Security-Policy"]

    assert f"'nonce-{_nonce_of(response)}'" in policy
    assert "unsafe-inline" not in policy


def test_the_nonce_is_not_reused_between_requests(logged_in):
    assert _nonce_of(logged_in.get("/")) != _nonce_of(logged_in.get("/"))


def test_the_chat_page_may_reach_the_upload_session(logged_in):
    """
    A direct upload PUTs to storage.googleapis.com. That is the only outside
    origin the page may talk to, and losing it makes every upload fail before a
    request reaches the app (research/0069).
    """
    policy = logged_in.get("/").headers["Content-Security-Policy"]

    assert "connect-src 'self' https://storage.googleapis.com" in policy


def test_no_template_uses_an_inline_style_attribute():
    """
    `style-src 'self'` blocks inline style attributes, and the browser does it
    silently - nothing 500s, the element just renders unstyled. That is how the
    usage bar sat at zero width until the first response landed. Anything
    dynamic has to go through the CSSOM instead.
    """
    offenders = [
        path.name
        for path in (Path(constants.PACKAGE_DIR) / "templates").glob("*.html")
        if "style=" in path.read_text()
    ]

    assert not offenders, f"inline style attributes are blocked by the CSP: {offenders}"


def test_a_page_maps_and_preloads_every_module_it_imports(logged_in):
    """
    A module missing from the map is fetched by its unhashed URL, which pins the
    browser to a stale copy for a year; one missing a preload costs a round trip.
    """
    body = logged_in.get("/").get_data(as_text=True)
    roots = (
        ("/static/", Path(constants.PACKAGE_DIR) / "static"),
        ("/chat-ui/", constants.PACKAGE_DIR / "ui"),
    )
    loaded, lazy = page_modules(roots, "/static/js/app.js")

    # The app's own modules, the package's, and the package's lazy libraries.
    assert {"/static/js/api.js", "/chat-ui/messages.js", "/chat-ui/vendor/marked.min.js"} <= set(
        loaded
    )
    assert "/chat-ui/vendor/temml.min.js" in lazy
    for module in loaded + lazy:
        assert f'"{module}": "{module}?v=' in body
    for module in loaded:
        assert f'rel="modulepreload" href="{module}?v=' in body


def test_imports_are_followed_through_whatever_shape_they_take(tmp_path):
    """Into the package's folder too, and on to the libraries beside its modules."""
    js, package = tmp_path / "static" / "js", tmp_path / "package"
    (package / "vendor").mkdir(parents=True)
    js.mkdir(parents=True)
    (js / "entry.js").write_text("import {\n  a,\n} from './one.js';\nimport './bare.js';\n")
    (js / "one.js").write_text(
        "import * as two from './two.js';\n"
        "import { m } from '/pkg/m.js';\n"
        "import('../vendor/x.js');\n"
    )
    (package / "m.js").write_text(
        "import { Lib } from './vendor/lib.min.js';\nimport('./vendor/late.min.js');\n"
    )
    for path in (js / "two.js", js / "bare.js", package / "vendor" / "lib.min.js"):
        path.write_text("")

    roots = (("/static/", tmp_path / "static"), ("/pkg/", package))
    assert page_modules(roots, "/static/js/entry.js") == (
        (
            "/pkg/m.js",
            "/pkg/vendor/lib.min.js",
            "/static/js/bare.js",
            "/static/js/one.js",
            "/static/js/two.js",
        ),
        ("/pkg/vendor/late.min.js", "/static/vendor/x.js"),
    )


def test_every_import_is_one_the_page_list_can_read():
    """An import written another way would be silently left out of the map."""
    for path in (Path(constants.PACKAGE_DIR) / "static" / "js").glob("*.js"):
        source = path.read_text()
        names = set(re.findall(r"""from ['"]([^'"]+)['"]""", source))
        assert all(
            re.fullmatch(r"(?:\./|/chat-ui/(?:vendor/)?)[\w-]+(?:\.min)?\.js", name)
            for name in names
        ), path.name


def test_a_static_file_is_sent_compressed(client):
    plain = client.get("/static/js/app.js")
    packed = client.get("/static/js/app.js", headers={"Accept-Encoding": "gzip"})

    assert "Content-Encoding" not in plain.headers
    assert packed.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in packed.headers["Vary"]
    unpacked = gzip.decompress(packed.data).decode()
    assert unpacked.count("\n") == plain.data.decode().count("\n")
    assert "el.form.addEventListener('submit'" in unpacked
    again = client.get(
        "/static/js/app.js",
        headers={"Accept-Encoding": "gzip", "If-None-Match": packed.headers["ETag"]},
    )
    assert again.status_code == 304


def test_only_comments_with_lines_to_themselves_are_left_out():
    source = (
        "/* one\n   two */\nconst a = 'https://x'; // kept\n  // gone\n"
        "const b = '/* not one */';\n  /** gone\n   * too */\nrun();\n"
    )
    assert without_comments(source.encode()).decode() == (
        "\n\nconst a = 'https://x'; // kept\n\nconst b = '/* not one */';\n\n\nrun();\n"
    )


def test_the_chat_stream_is_never_compressed(app):
    """Compressed, it arrives in one lump at the end and the whole point is lost."""

    @app.route("/stream-probe")
    def probe():
        return Response(iter(["event: delta\n\n" * 200]), mimetype="text/event-stream")

    response = app.test_client().get("/stream-probe", headers={"Accept-Encoding": "gzip"})

    assert "Content-Encoding" not in response.headers
