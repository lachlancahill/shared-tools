"""
What one app tells the kit about itself (research/0007, D8).

Everything that differs by *deployment* (project, database, buckets, secrets) is an
environment variable read by `constants`. Everything that differs by *app* is here:
the words on its page, which of the kit's tools it offers, what the model is told, and
which models it offers. Behaviour limits are the kit's own constants and the same for
every app.

`create_app` calls `configure` once, before any route runs; the modules that need the
config read it through `current()`, so an unconfigured import fails loudly rather than
quietly using another app's words.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chat_kit.skills import Skill
    from chat_kit.tools import ToolSpec

# The kit's own tool families (research/0007 D10). Each is a set of tools, the skill
# that documents them and the part of the system prompt that mentions them; an app
# that does not offer a family has none of the three. Uploads, projects, the code
# environment (on when a sandbox is configured) and the skill tools themselves are
# not families: every app has them.
WEB = "web"  # web_search, fetch_url, browse, and the preamble's guidance on them
WEB_TOOL_NAMES = frozenset({"web_search", "fetch_url", "browse"})
IMAGES = "images"  # generate_image, list_images
DASHBOARDS = "dashboards"  # check_dashboard; needs the code environment
FEEDBACK = "feedback"  # the suggestions loop a coding session triages
# Opt-in per project as well (`tool_groups.py`): an app offering one still leaves it
# off until a user ticks it on a project.
NZ_LAW = "nz-law"
PHOTO_OCR = "photo-ocr"
TOOL_FAMILIES = (WEB, IMAGES, DASHBOARDS, FEEDBACK, NZ_LAW, PHOTO_OCR)
# What an app gets unless it says otherwise. The two groups are off: few apps need
# them, and NZ law needs the NZ law service (shared-tools research/0008).
DEFAULT_TOOLS = (WEB, IMAGES, DASHBOARDS, FEEDBACK)


@dataclass(frozen=True)
class Tab:
    """One tab in the bar on every page (shared-tools 0017): the chat, or an app's page."""

    label: str
    href: str
    # Other paths that are this tab's pages too, so it is marked there: fitness's
    # exercise pages are Progress's.
    also: tuple[str, ...] = ()


@dataclass(frozen=True)
class MenuLink:
    """An app's own link in the bar's menu (shared-tools 0017): legal's Feedback and Corpus."""

    label: str
    href: str
    # One of the kit's icons, checked against its sprite at start.
    icon: str
    # Shown only to the kit's admin: legal's corpus tools.
    admins_only: bool = False


@dataclass(frozen=True)
class AppConfig:
    # The app's name, in the page title and at the top of the sidebar.
    name: str
    # The one line above the composer on a new chat.
    hello: str
    # What this app is for and what its own tools are about: a layer of the system prompt
    # after the preamble (`prompt.py`). Empty for a general assistant.
    about: str
    # What a new conversation's own half of the prompt starts as; the user can edit it.
    default_system_prompt: str
    # The models offered, by catalogue id, in menu order. Each must be one of
    # `llm.models.ALL_MODELS`; those whose provider has no key are left out.
    model_ids: tuple[str, ...]
    default_model_id: str
    # The cheap model that names new chats (`naming.py`).
    title_model_id: str
    # Which of TOOL_FAMILIES this app offers.
    tools: tuple[str, ...] = DEFAULT_TOOLS
    # The preamble, replaced. None: the kit's, built for `tools` (`prompt.preamble`). A
    # string: the app's own, with `{today}` replaced by the date. `prompt` exposes the
    # kit's sections, so an app can keep some and rewrite others.
    preamble: str | None = None
    # Sign-in (shared-tools 0007 D5, 0009). None: passwords, the kit's login and
    # signup pages. A callable: the app sits behind IAP, the user is IAP's header, and the
    # callable is the app's own second door (an allow-list, a staff-access record), asked
    # with the lowercased address on every request.
    iap_allows: Callable[[str], bool] | None = None
    # The app's own tools and skills, about its own data (shared-tools 0010), registered
    # after the kit's. A tool with `skill=None` is sent on every call; one naming a skill
    # is carried by it, as the kit's are. Each tool's `display` names it on the page.
    app_tools: tuple["ToolSpec", ...] = ()
    app_skills: tuple["Skill", ...] = ()
    # The app's own citation check, in place of the kit's NZ-only one (shared-tools 0011
    # D1): given a conversation's stored messages, the corpus snapshot it checked against
    # and each message's citations as `legal_corpus.verify.Citation.as_dict` gives them
    # (None for a message not checked). The links in them are the app's own pages. Set,
    # every conversation's answers are checked.
    check_answers: Callable[[list[dict]], tuple[str, list[list[dict] | None]]] | None = None
    # Tool groups every conversation has, without a project turning them on (0011 D2):
    # legal's student is NZ-qualified, so NZ law is always in reach. Each must be in `tools`.
    always_on: tuple[str, ...] = ()
    # The tabs of the bar on every page, the chat one of them (shared-tools 0017), in
    # order. A callable is asked with the viewer's id on each page, for tabs that follow
    # grants (the clinic app's workspaces); it is given "" when nobody is signed in. Empty:
    # the bar holds the app's name and its menu, which is all a chat-only app needs.
    nav: tuple[Tab, ...] | Callable[[str], tuple[Tab, ...]] = ()
    # The app's own links in the bar's menu, after Settings and before Admin.
    menu: tuple[MenuLink, ...] = ()
    # Where the chat page is (shared-tools 0012). `/` unless the app's own home is there:
    # fitness's workout logger, the clinic app's dashboards. The API stays under /api/.
    chat_path: str = "/"
    # What the app's data says now, as a layer at the foot of the prompt (shared-tools
    # 0013): fitness's session in progress, last session and next in the rotation. Given
    # the user's id; computed once per turn, so it is fixed for the turn's tool loop.
    status: Callable[[str], str] | None = None
    # The address of the app's tab icon on the kit's pages, e.g. moving-house's
    # "/house-static/favicon.svg" (shared-tools 0022 D2). "": the kit's chat icon.
    icon: str = ""
    # "" lets each person choose light, dark or the system's on Settings; "light" or
    # "dark" fixes it (shared-tools 0013): fitness is dark only, used on a phone in a gym.
    theme: str = ""
    # The people admitted to a household app share its chats and project files. Their
    # identities, profiles, personal saved prompts and usage records remain individual.
    shared_chats: bool = False
    # The app's own files for the chat page (shared-tools 0016), served at /app-static/
    # with the kit's content hashes, and the ES module among them the page imports.
    # The module's `segments` draw the app's own segment types, { type: (message,
    # segment) => … }, which its tools make with `ToolContext.shared` and the answer
    # places with `ToolContext.place`. Its `newChat(host, { ask })`, if it exports one,
    # draws the app's own controls on a new chat into `host`, and `ask({ question,
    # skills, title })` starts the chat (shared-tools 0018): the clinic app's saved
    # questions, filled from its data. None: the kit's page alone.
    page_folder: Path | None = None
    page_module: str = ""
    # Which of the app's skills a person may load, asked with their user id and the
    # skill's name (shared-tools 0016 D3): the clinic app's tables follow each person's
    # workspace grants. A skill refused is absent from their index, refuses a load and
    # carries no tools for them, as if it did not exist. None: every skill for everyone.
    skill_allowed: Callable[[str, str], bool] | None = None
    # Every conversation has the code environment, as a project's do (shared-tools 0016
    # D5): the clinic app's tools read each conversation's attachments from its workspace.
    # Needs the sandbox; its toggle is gone from the page.
    code_always: bool = False


_current: AppConfig | None = None


def configure(config: AppConfig) -> None:
    """Install the app's config. Called by `create_app`, and by tests."""
    unknown = sorted(set(config.tools) - set(TOOL_FAMILIES))
    if unknown:
        raise ValueError(f"Unknown tool families in the app's config: {unknown}")
    reserved = sorted(WEB_TOOL_NAMES.intersection(spec.name for spec in config.app_tools))
    if reserved:
        raise ValueError(f"Web tool names are reserved for the kit: {reserved}")
    from chat_kit import constants

    if config.theme not in ("", "light", "dark"):
        raise ValueError(f"No such theme: {config.theme!r}")
    if config.shared_chats and config.iap_allows is None:
        raise ValueError("Shared chats require the app's IAP membership check.")
    if not set(config.always_on) <= set(config.tools):
        raise ValueError("A group that is always on must be one the app offers (`tools`).")
    if bool(config.page_module) != (config.page_folder is not None) or (
        config.page_module and not (config.page_folder / config.page_module).is_file()
    ):
        raise ValueError("A page module needs its folder, and must be a file in it.")
    tabbed = isinstance(config.nav, tuple) and config.nav
    if tabbed and config.chat_path not in {tab.href for tab in config.nav}:
        raise ValueError("The bar's tabs must include the chat, at `chat_path`.")
    if NZ_LAW in config.tools and not constants.NZ_LAW_URL:
        raise ValueError("The app offers nz-law, so it needs NZ_LAW_URL: the NZ law service.")
    global _current
    _current = config
    # The model, tool and skill registries are derived from it, so they are rebuilt
    # here rather than read off the config on every call.
    from chat_kit import skills, tools
    from chat_kit.llm import models

    models.use(config)
    tools.use(config)
    skills.use(config)
    _check_app_registry(config)
    _check_icons(config)


def _check_app_registry(config: AppConfig) -> None:
    """
    The app's tools and skills agree with each other, or the app does not start.

    The kit's own two registries are held together by its tests; an app's are checked
    here, because a skill naming a tool nobody registered would be loaded and then
    fail on every call.
    """
    from chat_kit import skills, tools

    for skill in config.app_skills:
        for name in skill.tools:
            spec = tools.TOOLS_BY_NAME.get(name)
            if spec is None or spec.skill != skill.name:
                raise ValueError(f"Skill {skill.name!r} carries {name!r}, which is not its tool.")
    for spec in config.app_tools:
        carrier = skills.SKILLS_BY_NAME.get(spec.skill) if spec.skill else None
        if spec.skill and (carrier is None or spec.name not in carrier.tools):
            raise ValueError(f"Tool {spec.name!r} names skill {spec.skill!r}, which lacks it.")


def _check_icons(config: AppConfig) -> None:
    """Every icon the app names is in the kit's sprite, or it would draw as nothing."""
    from chat_kit import constants

    sprite = (constants.PACKAGE_DIR / "static" / "icons.svg").read_text()
    named = [link.icon for link in config.menu]
    named += [spec.display.icon for spec in config.app_tools if spec.display is not None]
    missing = sorted({icon for icon in named if f'id="{icon}"' not in sprite})
    if missing:
        raise ValueError(f"No such icons in the kit's sprite: {missing}")


def current() -> AppConfig:
    """The installed config. Raises if `configure` has not run: no app, no defaults."""
    if _current is None:
        raise RuntimeError("chat_kit is not configured: call chat_kit.create_app(config) first.")
    return _current


def offers(family: str) -> bool:
    """Whether this app offers one of the kit's tool families."""
    return family in current().tools


# A storage scope, never a login identity (IAP ids in these apps are email addresses).
SHARED_CHAT_SCOPE = "@app-shared-chats"


def chat_owner(user_id: str) -> str:
    """The owner key for chats and project files, not the person charged for a turn."""
    return SHARED_CHAT_SCOPE if current().shared_chats else user_id
