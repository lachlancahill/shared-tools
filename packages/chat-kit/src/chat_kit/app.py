"""
The application factory: one call builds a whole chat app (research/0007).

An app passes its `AppConfig`; everything else - routes, templates, static files,
chat-ui's modules - is the kit's.
"""

import logging
import secrets
from datetime import timedelta
from pathlib import Path

from flask import (
    Blueprint,
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    request,
    send_from_directory,
    url_for,
)
from flask_login import LoginManager, login_required

from chat_kit import config, constants
from chat_kit.config import AppConfig
from chat_kit.data.users import User
from chat_kit.security import get_csrf_token, verify_csrf
from chat_kit.static_assets import compress, page_modules, static_digest

logger = logging.getLogger(__name__)

# Set by IAP on every request it admits, as "accounts.google.com:<email>".
IAP_EMAIL_HEADER = "X-Goog-Authenticated-User-Email"


def iap_email(header: str) -> str | None:
    """
    The signed-in address from IAP's header, or None when it names nobody we accept.

    Only Google accounts are accepted, lowercased, and never with a `/`, because the
    address becomes the user's document id. Off Cloud Run there is no IAP: the developer
    is `LOCAL_IAP_EMAIL`, which is never set on a deployment.
    """
    if not header:
        return constants.LOCAL_IAP_EMAIL or None
    issuer, _, email = header.partition(":")
    email = email.lower()
    if issuer != "accounts.google.com" or not email or "/" in email:
        return None
    return email


def create_app(app_config: AppConfig) -> Flask:
    """Create and configure the Flask application for one app."""
    app = Flask(__name__, static_folder=None)
    _install(app, app_config, hosted=False)
    return app


def init_app(server: Flask, app_config: AppConfig) -> None:
    """Install the kit on a host Flask server. Its own pages keep their request policies.

    Reserve /static/ for the kit: construct the host with static_folder=None and serve
    its assets from a blueprint or Dash's /assets/. Install before serving any requests.
    """
    _install(server, app_config, hosted=True)


def _install(app: Flask, app_config: AppConfig, *, hosted: bool) -> None:
    config.configure(app_config)
    previous = set(app.view_functions)
    if "static" in previous:
        raise ValueError(
            "Reserve /static/ for chat-kit: construct the server with static_folder=None"
        )
    app.static_folder = str(constants.PACKAGE_DIR / "static")
    app.add_url_rule("/static/<path:filename>", endpoint="static", view_func=app.send_static_file)
    app.register_blueprint(
        Blueprint(
            "kit_templates", __name__, template_folder=str(constants.PACKAGE_DIR / "templates")
        )
    )

    app.config.update(
        SECRET_KEY=constants.SECRET_KEY,
        # The session cookie is the only thing standing between a stranger and
        # a user's conversations, so it gets the full set of hardening flags.
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Secure only where we actually serve HTTPS - see IS_HTTPS_DEPLOYMENT.
        SESSION_COOKIE_SECURE=constants.IS_HTTPS_DEPLOYMENT,
        # The CSRF token lives in the session, so the session lasts as long as the
        # remembered sign-in (Flask-Login's default, a year): see security.py. Not
        # rewritten on every response, so a slow one cannot put back an older copy.
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
        SESSION_REFRESH_EACH_REQUEST=False,
        REMEMBER_COOKIE_SECURE=constants.IS_HTTPS_DEPLOYMENT,
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE="Lax",
        # Attachments go straight to GCS now, so this is no longer the 200 MB
        # file cap (research/0069). It remains for the local inline fallback and
        # for the rest of the JSON, and stays under Cloud Run's 32 MiB request
        # limit. A request over this is rejected before any route runs, which is
        # why the browser checks the inline cap before sending.
        MAX_CONTENT_LENGTH=constants.MAX_INLINE_REQUEST_BYTES,
        # Safe only because every static URL carries a content hash below. On a
        # cold start each asset request is a Python request contending with the
        # instance that is still booting, so not making them at all is the win.
        SEND_FILE_MAX_AGE_DEFAULT=constants.STATIC_CACHE_SECONDS,
    )

    # The served folders: the page's own, and the transcript's modules (chat-ui, now part
    # of the kit: research/0007 D3), each at the path it always had.
    folders = {"static": Path(app.static_folder), "chat_ui": constants.PACKAGE_DIR / "ui"}
    prefixes = {"static": "/static/", "chat_ui": "/chat-ui/"}
    # The app's own files for the chat page (shared-tools 0016), hashed like the kit's.
    if app_config.page_folder is not None:
        folders["app_static"] = app_config.page_folder
        prefixes["app_static"] = "/app-static/"
    roots = tuple((prefixes[endpoint], folder) for endpoint, folder in folders.items())

    # The transcript's modules and stylesheet. Cached for a year only when the URL
    # carries their hash; a URL a module makes for itself (the icon sprite, beside
    # icons.js) does not, so it is asked about again rather than kept stale.
    @app.route("/chat-ui/<path:filename>", endpoint="chat_ui")
    def chat_ui_file(filename: str):
        max_age = constants.STATIC_CACHE_SECONDS if "v" in request.args else 0
        return send_from_directory(folders["chat_ui"], filename, max_age=max_age)

    if app_config.page_folder is not None:

        @app.route("/app-static/<path:filename>", endpoint="app_static")
        def app_static_file(filename: str):
            max_age = constants.STATIC_CACHE_SECONDS if "v" in request.args else 0
            return send_from_directory(folders["app_static"], filename, max_age=max_age)

    # Append ?v=<content hash> to every url_for of a served file, so a year-long
    # cache still picks up a changed asset on the next deploy.
    @app.url_defaults
    def add_static_digest(endpoint: str, values: dict) -> None:
        if endpoint not in folders or "filename" not in values:
            return
        digest = static_digest(folders[endpoint], values["filename"])
        if digest:
            values["v"] = digest

    # No template asks who is signed in, and the context processor would load the
    # user from Firestore for every page (research/0076 D3).
    login_manager = LoginManager()
    login_manager.init_app(app, add_context_processor=False)
    login_manager.login_view = "auth.login"

    # A script that asks the API is told, so it can send the person to sign in; a
    # redirect would hand it the login page as its answer.
    @login_manager.unauthorized_handler
    def unauthorized():
        if app_config.iap_allows is not None:
            abort(403)
        if request.path.startswith("/api/"):
            return jsonify({"error": "Sign in to continue."}), 401
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))

    if app_config.iap_allows is None:
        login_manager.user_loader(User.get_by_id)
        app.config["ACCOUNT_CREATION_SECRET"] = constants.invitation_secret()
    else:
        # IAP is the service's only invoker, so its header is the identity and the app's
        # own policy is a second door (shared-tools 0009 D1). Both of Flask-Login's paths
        # answer from the header and ignore the id they are handed, so no cookie can name
        # anyone: not a session, and not a remember-me cookie, which Flask-Login would
        # otherwise consult in place of the request loader.
        def iap_user(_ignored) -> User | None:
            email = iap_email(request.headers.get(IAP_EMAIL_HEADER, ""))
            if email is None or not app_config.iap_allows(email):
                logger.warning("IAP identity %r refused for %s", email, request.path)
                return None
            return User.from_iap(email)

        login_manager.user_loader(iap_user)
        login_manager.request_loader(iap_user)
        # Flask-Login reads a `remember_token` cookie *instead of* the request loader,
        # and refuses everyone when it does not decode. A password app on the same host
        # (two apps run locally both on localhost) would lock this one out with its
        # cookie, so an IAP app looks for one under a name it never sets.
        app.config["REMEMBER_COOKIE_NAME"] = "iap_app_sets_no_remember_cookie"

        # When IAP's own sign-in lapses it can answer the page's requests with 401, and the
        # page goes to /login (csrf.js). Going there signs in again through IAP; this
        # then sends the person back to where they were.
        @app.get("/login")
        def iap_signed_in_again():
            from chat_kit.routes.auth import _safe_next_url

            return redirect(_safe_next_url(request.args.get("next")))

    # The page asks for the current token when its own has gone stale (static/js/csrf.js).
    # Both sign-in modes have it, so it is not one of the password routes.
    @app.get("/api/csrf")
    @login_required
    def csrf():
        return jsonify({"token": get_csrf_token()})

    @app.before_request
    def kit_csrf():
        if not hosted or request.endpoint in kit_endpoints:
            return verify_csrf()
        return None

    # Make the CSRF token available to every template without each view
    # having to pass it.
    @app.context_processor
    def inject_csrf_token() -> dict[str, str]:
        return {"csrf_token": get_csrf_token()}

    # The app's name and words, for every template.
    @app.context_processor
    def inject_app_config() -> dict[str, AppConfig]:
        return {"app_config": app_config}

    # The import map in index.html is an inline script, and inline scripts are
    # exactly what `script-src 'self'` is meant to stop. A per-request nonce
    # admits that one element without opening the door to injected script the
    # way 'unsafe-inline' would - which matters a lot here, because the page
    # renders untrusted model output.
    @app.context_processor
    def inject_script_nonce() -> dict[str, str]:
        if not hasattr(g, "script_nonce"):
            g.script_nonce = secrets.token_urlsafe(16)
        return {"script_nonce": g.script_nonce}

    # The bar on every page (shared-tools 0017), for the kit's templates and the app's.
    from chat_kit import nav

    app.add_template_global(nav.bar, "kit_nav")
    app.add_template_global(nav.head, "kit_nav_head")

    # The modules a page's entry script imports, for its import map and preloads.
    @app.template_global("page_modules")
    def modules_for(entry: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return page_modules(roots, f"/static/js/{entry}")

    # A served file's hashed URL, from its plain path.
    @app.template_global("hashed_url")
    def hashed_url(path: str) -> str:
        for endpoint, prefix in prefixes.items():
            if path.startswith(prefix):
                return url_for(endpoint, filename=path.removeprefix(prefix))
        raise ValueError(f"{path} is in no served folder")

    @app.after_request
    def kit_compress(response):
        return compress(response) if not hosted or request.endpoint in kit_endpoints else response

    # Every script and style is served from our own origin now that marked and
    # DOMPurify are vendored, so the policy can forbid external sources
    # outright. That matters because this app renders untrusted model output.
    @app.after_request
    def set_security_headers(response):
        if hosted and request.endpoint not in kit_endpoints:
            return response
        # Only pages that rendered a template have a nonce; API and static
        # responses carry no inline script and so need no allowance.
        nonce = f"'nonce-{g.script_nonce}' " if hasattr(g, "script_nonce") else ""
        response.headers.setdefault(
            "Content-Security-Policy",
            f"default-src 'self'; script-src 'self' {nonce}".rstrip()
            + "; "
            # The nonce admits the one <style> that imports chat-ui's stylesheet into
            # its layer (_ui.html). Style attributes stay refused.
            f"style-src 'self' {nonce}".rstrip()
            + "; "
            "img-src 'self' data:; "
            # The one outside origin the page may talk to: a direct upload PUTs
            # to a GCS resumable session. It carries no cookie and is scoped to
            # one staging object (research/0069).
            "connect-src 'self' https://storage.googleapis.com; "
            "frame-ancestors 'none'; "
            "base-uri 'none'; "
            "form-action 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # A hashed URL's bytes never change, so a reload need not ask about them: on a
        # cold start each such question is a request to an instance still booting.
        if request.endpoint in folders and "v" in request.args:
            response.cache_control.immutable = True
        elif request.endpoint == "static" and request.view_args["filename"].endswith(".js"):
            # A host's bar has no import map. Revalidate its unversioned imports.
            response.cache_control.max_age = 0
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    from chat_kit.routes.admin import admin_bp
    from chat_kit.routes.auth import auth_bp
    from chat_kit.routes.chat import chat_bp
    from chat_kit.routes.chat import index as chat_index
    from chat_kit.routes.dashboards import dashboards_bp
    from chat_kit.routes.dictation import dictation_bp
    from chat_kit.routes.feedback import feedback_bp
    from chat_kit.routes.projects import projects_bp
    from chat_kit.routes.prompts import prompts_bp
    from chat_kit.routes.stream import stream_bp
    from chat_kit.routes.uploads import uploads_bp

    app.register_blueprint(admin_bp)
    if app_config.iap_allows is None:
        app.register_blueprint(auth_bp)
    app.register_blueprint(chat_bp)
    # At the app's own path (shared-tools 0012), so the app's home can keep `/`.
    app.add_url_rule(app_config.chat_path, "chat.index", chat_index)
    app.register_blueprint(dashboards_bp)
    app.register_blueprint(dictation_bp)
    if config.FEEDBACK in app_config.tools:
        app.register_blueprint(feedback_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(prompts_bp)
    app.register_blueprint(stream_bp)
    app.register_blueprint(uploads_bp)
    kit_endpoints = set(app.view_functions) - previous

    # Log what actually got wired up. This was previously reported as a model
    # count but was counting providers, which made a misconfigured deployment
    # look healthy.
    from chat_kit.llm import AVAILABLE_MODELS

    providers = sorted({m.provider.value for m in AVAILABLE_MODELS})
    logger.info(
        "Application ready: %d models across %d providers (%s)",
        len(AVAILABLE_MODELS),
        len(providers),
        ", ".join(providers) or "none",
    )
