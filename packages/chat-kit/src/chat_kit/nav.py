"""
The bar on every page of every app (shared-tools 0017).

One definition (`AppConfig.nav`, `AppConfig.menu`), rendered here on the server for the
person asking and the page they are on: the app's name, its tabs with the current one
marked, and one menu (Settings, the theme, the app's own links, Admin, Log out). The
kit's pages include it from their templates; an app's Jinja pages call `kit_nav()` from
their base template; Dash calls `bar` from its `interpolate_index`. There is no client
fetch and no second implementation: `static/js/nav.js` applies the theme, lets a page
claim the tabs whose paths it draws itself (0019), and keeps tab and page state (0021).

The markup is self-contained: `static/nav.css` styles it under `.kit-nav` with the kit's
own tokens, so it looks the same on a page that loads none of the kit's other CSS (a
Dash page, fitness's logger) and an app's element rules cannot reach in, because none of
its elements is a `nav` or a `header`.
"""

from hashlib import sha256

from flask import g, render_template, request, session
from flask_login import current_user
from markupsafe import Markup

from chat_kit import config
from chat_kit.config import Tab

# The cookie nav.js keeps the theme showing in, the system's resolved in the browser when
# the choice is System (0019 D2), so a page drawn on the server draws what the browser
# shows: the clinic app's charts are made with the palette of the theme showing.
THEME_COOKIE = "theme"
THEMES = ("light", "dark")
# The kit's own pages that belong to the chat tab: a project's home.
CHAT_PAGES = ("/projects/",)


def viewer_id() -> str:
    """
    Who is looking, without a database read: on an IAP app the address IAP names, even
    when the app's own door refuses it, because a page the kit does not guard (a Dash page
    of the clinic app, for someone without Ask) still has a bar and its tabs follow
    grants; on a password app the id the session holds. "" when nobody is signed in.
    """
    if config.current().iap_allows is not None:
        from chat_kit.app import IAP_EMAIL_HEADER, iap_email

        return iap_email(request.headers.get(IAP_EMAIL_HEADER, "")) or ""
    return session.get("_user_id", "")


def _signed_in_user():
    """
    The signed-in user, or None when nobody is, or when this is the chat page and the
    user has not been loaded: that page reads no database (chat research/0076 D3), so its
    bar's name, spend and admin links are filled from its bootstrap (sidebar.js).
    """
    if request.endpoint == "chat.index" and "_login_user" not in g:
        return None
    return current_user if current_user.is_authenticated else None


def tabs_for(viewer: str) -> tuple[Tab, ...]:
    """The app's tabs for this person: its fixed tuple, or what its callable grants."""
    nav = config.current().nav
    return nav(viewer) if callable(nav) else nav


def _owns(tab: Tab, path: str) -> int:
    """How long a prefix of `path` this tab owns (0: none), so the longest one is marked."""
    owned = [tab.href, *tab.also]
    if tab.href == config.current().chat_path:
        owned += CHAT_PAGES
    best = 0
    for prefix in owned:
        stem = prefix.rstrip("/")
        # `/` owns only itself, or every tab would be the home page's.
        if path in (prefix, stem) or (stem and path.startswith(stem + "/")):
            best = max(best, len(prefix))
    return best


def current_tab(tabs: tuple[Tab, ...], path: str) -> Tab | None:
    """The tab the page at `path` is under: the one owning the longest part of it."""
    lengths = [(_owns(tab, path), index) for index, tab in enumerate(tabs)]
    length, index = max(lengths, default=(0, -1))
    return tabs[index] if length else None


def chosen_theme() -> str:
    """
    The theme this page is drawn in: the app's fixed one, else the one showing in this
    browser when nav.js last ran ("light", "dark", the system's when the choice is
    System), else "" before it has run here once. A page drawn in the wrong one hears
    `kit-theme` as soon as nav.js runs, and redraws.
    """
    fixed = config.current().theme
    if fixed:
        return fixed
    chosen = request.cookies.get(THEME_COOKIE, "")
    return chosen if chosen in THEMES else ""


def bar(path: str | None = None, note: str | Markup = "") -> Markup:
    """
    The bar's markup for the person asking, at `path` (the request's own by default).

    `note` is a short text the app shows beside the menu on that page: the clinic app's
    "data as at" date, which decides whether any number under it can be trusted. Escaped
    unless it is already `Markup`.
    """
    path = request.path if path is None else path
    app_config = config.current()
    viewer = viewer_id()
    tabs = tabs_for(viewer)
    user = _signed_in_user()
    # On the chat page everyone is signed in, whether or not the user was loaded.
    on_chat = request.endpoint == "chat.index"
    return Markup(
        render_template(
            "kit_nav.html",
            app_config=app_config,
            tabs=tabs,
            current=current_tab(tabs, path),
            home=tabs[0].href if tabs else app_config.chat_path,
            signed_in=on_chat or user is not None,
            user=user,
            # Admin links are drawn for an admin, or drawn hidden for bootstrap to show
            # when who this is is not yet known (`_signed_in_user`).
            admin="yes" if user is not None and user.is_admin else ("later" if on_chat else ""),
            note=note,
            # A second person using this browser must not inherit the first's drafts.
            state_scope=sha256(
                f"{app_config.name}\0{viewer or (user.id if user else '')}".encode()
            ).hexdigest()[:24],
        )
    )


def head() -> Markup:
    """The bar's stylesheet and script, for the `<head>` of a page that is not the kit's."""
    return Markup(render_template("kit_nav_head.html"))
