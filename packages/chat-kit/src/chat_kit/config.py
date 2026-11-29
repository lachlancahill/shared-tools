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

# The kit's own tool families (research/0007 D10). Each is a set of tools, the skill
# that documents them and the part of the system prompt that mentions them; an app
# that does not offer a family has none of the three. Uploads, projects, the code
# environment (on when a sandbox is configured) and the skill tools themselves are
# not families: every app has them.
WEB = "web"  # web_search, fetch_url, browse, and the preamble's guidance on them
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


_current: AppConfig | None = None


def configure(config: AppConfig) -> None:
    """Install the app's config. Called by `create_app`, and by tests."""
    unknown = sorted(set(config.tools) - set(TOOL_FAMILIES))
    if unknown:
        raise ValueError(f"Unknown tool families in the app's config: {unknown}")
    from chat_kit import constants

    if NZ_LAW in config.tools and not constants.NZ_LAW_URL:
        raise ValueError("The app offers nz-law, so it needs NZ_LAW_URL: the NZ law service.")
    global _current
    _current = config
    # The model registry is derived from it, so it is rebuilt here rather than
    # read off the config on every call.
    from chat_kit.llm import models

    models.use(config)


def current() -> AppConfig:
    """The installed config. Raises if `configure` has not run: no app, no defaults."""
    if _current is None:
        raise RuntimeError("chat_kit is not configured: call chat_kit.create_app(config) first.")
    return _current


def offers(family: str) -> bool:
    """Whether this app offers one of the kit's tool families."""
    return family in current().tools
