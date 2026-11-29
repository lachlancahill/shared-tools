"""
The tools the model can call, and the one place they are run.

The loop that drives these lives in chat_kit/turn.py, inside the SSE generator,
so a tool call is just another step of the same request - see research/0012.
This module is only the registry and the dispatch.

The registry is a fixed tuple, deliberately. Tool definitions are serialised
*ahead* of the system prompt in an Anthropic request, so a tool list that varies
between turns changes the prompt prefix and invalidates the conversation's
prompt cache - the single biggest cost lever in the app (research/0002). A test
pins both the membership and the order.

**A skill may carry tools; the tool array may not change** (research/0039). Those
two halves are one rule. A tool with a `skill` is registered here and is *not*
sent by `tools_for()` - absent from the request, so absent from the model's
context, which is the same fact as the saving, since tool definitions are billed
as prompt tokens. It is documented in the skill's body, called through the one
permanent `use_skill_tool`, and gated in `run_tool`: not loaded means the body
comes back instead, and the arguments are checked here because the provider is
no longer checking them.
"""

import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass

from nz_law import skill as nz_skill
from photo_ocr import skill as photo_skill

from chat_kit import config, skills, tool_groups
from chat_kit.data import conversations
from chat_kit.llm.base import ToolCall, ToolResult
from chat_kit.tools import nz, photo
from chat_kit.tools.browse import BROWSE_SCHEMA, browse
from chat_kit.tools.code import (
    EDIT_FILE_SCHEMA,
    LIST_FILES_SCHEMA,
    READ_FILE_SCHEMA,
    RUN_COMMAND_SCHEMA,
    WRITE_FILE_SCHEMA,
    edit_file,
    list_files,
    read_file,
    run_command,
    write_file,
)
from chat_kit.tools.context import ToolContext
from chat_kit.tools.dashboard import CHECK_DASHBOARD_SCHEMA, check_dashboard
from chat_kit.tools.fetch import FETCH_URL_SCHEMA, fetch_url
from chat_kit.tools.image_generation import (
    GENERATE_IMAGE_SCHEMA,
    LIST_IMAGES_SCHEMA,
    generate_image,
    list_images,
)
from chat_kit.tools.pdf import READ_PDF_SCHEMA, read_pdf
from chat_kit.tools.search import WEB_SEARCH_SCHEMA, web_search
from chat_kit.tools.share import SHARE_FILE_SCHEMA, share_file
from chat_kit.tools.skill import (
    LOAD_SKILL_SCHEMA,
    USE_SKILL_TOOL_SCHEMA,
    check_arguments,
    render_body,
)
from chat_kit.tools.suggest import (
    LOG_SUGGESTION_SCHEMA,
    SEARCH_SUGGESTIONS_SCHEMA,
    UPDATE_SUGGESTION_SCHEMA,
    log_suggestion,
    search_suggestions,
    update_suggestion,
)
from chat_kit.tools.view_image import VIEW_IMAGE_SCHEMA, view_image

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Display:
    """
    How the page names an app's tool in its folded lines of work (shared-tools 0010).

    The kit's own tools are named in `static/js/tools.js`; an app's are named here, beside
    the schema, and reach the page in its settings, so an app keeps no JavaScript table.
    """

    # One of the kit's icons (`static/icons.svg`).
    icon: str
    # While it runs, and on its step once it has: "Searching the law", "Searched".
    now: str
    done: str
    # What it adds to the folded line: once, and `#` times ("read # sources").
    one: str
    many: str = ""
    # The argument that says what a call is working on, shown after the words.
    detail: str = ""
    # Another tool it is counted with on the folded line, if any.
    counted_with: str = ""


@dataclass(frozen=True)
class ToolSpec:
    """
    One callable tool: what the model is told about it, and what runs.

    `parameters` is a JSON Schema object. Both providers accept JSON Schema -
    Anthropic calls the field `input_schema`, OpenAI nests it under
    `function.parameters` - so the schema itself is written once here and each
    client only rewraps it.
    """

    name: str
    description: str
    parameters: dict
    run: Callable[..., str]
    # The skill that carries this tool, or None for the base set that is always
    # sent (research/0039). A tool with a skill is left out of `tools_for()`: the
    # model learns its name, description and argument shape from the skill body
    # and calls it through `use_skill_tool`. Registered and sent are separate,
    # which is what lets `run_tool` find it exactly as it finds any other.
    skill: str | None = None
    # The kit's tool family it belongs to (config.TOOL_FAMILIES), for a tool sent
    # without a skill. A tool a family's skill carries belongs to that family already.
    family: str | None = None
    # How the page names it: an app's tools only (the kit's are in static/js/tools.js).
    display: Display | None = None

    @property
    def offered(self) -> bool:
        """Whether this app offers the tool: no family, or one the app lists."""
        family = self.family or (self.skill if self.skill in config.TOOL_FAMILIES else None)
        return family is None or config.offers(family)


# --- The two tools that make skills work -----------------------------------------------
#
# Defined ahead of `TOOLS` because the tuple holds the function objects. Both read
# the registry (`TOOLS_BY_NAME`) at call time, which is why they live in this
# module rather than in tools/skill.py, which the registry imports.


def skill_body(name: str) -> str:
    """The full text of a skill, with its tools documented. See `skill.render_body`."""
    return render_body(skills.SKILLS_BY_NAME[name], TOOLS_BY_NAME)


def load_skill(name: str, context: "ToolContext") -> str:
    """
    Fetch one skill into this conversation.

    Loading is a change to *this turn* - the name goes on `context.skills`, so a
    tool the skill carries is callable in the next iteration - and to every turn
    after, through the conversation document, which is what the next turn's
    system prompt is built from. Loading a skill twice is harmless and says so.

    An unknown name is answered with the names that exist. Told an invented name
    is wrong, a model invents another; shown the list, it picks from it.
    """
    skill = skills.SKILLS_BY_NAME.get(name)
    visible = skills.visible(
        tool_groups.enabled(context.tool_groups, context.username), context.user_id
    )
    if skill is None or skill not in visible:
        return (
            f"There is no skill named `{name}`. The skills you can load are: "
            + ", ".join(s.name for s in visible)
            + "."
        )
    if name in context.skills:
        return f"The `{name}` skill is already loaded; its instructions are in front of you."

    context.skills.append(name)
    conversations.add_skill(context.conversation_id, name)
    logger.info("Loaded skill %s in conversation %s", name, context.conversation_id)
    return skill_body(name)


def use_skill_tool(name: str, arguments: dict, context: "ToolContext") -> str:
    """
    Call a tool a skill carries.

    The one permanent definition the deferred tools are called through, so the
    tool array is byte-identical whatever has been loaded. It is a thin envelope:
    it builds the call it stands for and hands it to `run_tool`, where the gate
    for a deferred tool - is its skill loaded, are its arguments what the schema
    says - applies exactly as it does to the same tool named directly.
    """
    if not isinstance(arguments, dict):
        return (
            f"Error: the arguments for `{name}` must be an object of named arguments, "
            f"not {type(arguments).__name__}."
        )
    result = run_tool(ToolCall(id="", name=name, arguments=arguments), context)
    return context.fail(result.content) if result.failed else result.content


KIT_TOOLS: tuple[ToolSpec, ...] = (
    (
        ToolSpec(
            name="web_search",
            family=config.WEB,
            description=(
                "Search the web and return a list of results with titles, URLs and short "
                "snippets. Use this to find pages; use fetch_url to read one."
            ),
            parameters=WEB_SEARCH_SCHEMA,
            run=web_search,
            # Takes the ToolContext so it can enforce its per-turn budget: a failed
            # search must not become a burst of near-identical queries that trips
            # the provider's rate limiter for the next real one (research/0028).
        ),
        ToolSpec(
            name="fetch_url",
            family=config.WEB,
            description=(
                "Fetch a web page or PDF and return its main text content, with the markup, "
                "navigation and boilerplate stripped out. Returns a note of how much text "
                "was extracted from how much source: a very small extraction from a large "
                "page usually means the page renders its content with JavaScript, or is "
                "showing a block or consent screen, rather than that the page is empty."
            ),
            parameters=FETCH_URL_SCHEMA,
            run=fetch_url,
            # Takes the ToolContext for the turn's web memory: a page already read,
            # or a host that has already refused this tool, is answered from it
            # rather than fetched again (research/debug/2026-08-23).
        ),
        ToolSpec(
            name="browse",
            family=config.WEB,
            description=(
                "Render a web page in a real browser and return its readable text. Use this "
                "when fetch_url reports a very small extraction from a large page - the page "
                "then renders its content with JavaScript or blocks plain HTTP clients, and "
                "browse executes it in a browser to get the text that fetch_url could not. "
                "It also returns the page's own links, which is how you get the URL of a "
                "result on a search or listing page - the extracted text alone has the titles "
                "but not the addresses. Sessions do not persist between calls, so a page that "
                "needs a login cannot be read this way."
            ),
            parameters=BROWSE_SCHEMA,
            run=browse,
            # Same web memory as fetch_url, kept separate per tool so that a host
            # refusing plain HTTP does not stop the browser trying - which is the
            # whole point of this tool.
        ),
        # The three suggestion tools. Carried by the `feedback` skill since
        # research/0039: they were 1,878 of the 3,600 serialised characters of tool
        # definitions, read on every call of every conversation, and four in five
        # conversations never touched them. See tools/suggest.py for why
        # deduplication is the model's judgement rather than a check here.
        ToolSpec(
            name="search_suggestions",
            description=(
                "List the limitations already recorded, so you can tell whether the one you "
                "just hit is new. Call this with no query before logging anything - there are "
                "few enough to read them all, and the same gap is often already there in "
                "different words."
            ),
            parameters=SEARCH_SUGGESTIONS_SCHEMA,
            run=search_suggestions,
            skill="feedback",
        ),
        ToolSpec(
            name="log_suggestion",
            description=(
                "Record a limitation of your own tools or environment that stopped you "
                "answering properly - something you had no tool for, a page you could not "
                "read, a budget you ran out of. Call search_suggestions first; only log when "
                "nothing on that list is the same request."
            ),
            parameters=LOG_SUGGESTION_SCHEMA,
            run=log_suggestion,
            skill="feedback",
        ),
        ToolSpec(
            name="update_suggestion",
            description=(
                "Add this turn's example to a limitation that is already recorded, and count "
                "it as hit again. Prefer this over logging a second, near-identical entry."
            ),
            parameters=UPDATE_SUGGESTION_SCHEMA,
            run=update_suggestion,
            skill="feedback",
        ),
        # Image generation and editing, carried by the `images` skill (research/0040):
        # the capability 0039 was built to gate. Both take the context - one for the
        # hand-off queue and the charge it records, the other for the conversation
        # whose images it lists. Neither is ever in the sent array.
        ToolSpec(
            name="generate_image",
            description=(
                "Make a picture from a description, or a changed version of existing images. "
                "Give the stored names of existing images in `images` to edit or combine "
                "them; leave it out to draw from the prompt alone. The picture is shown to the "
                "user in the conversation, and the result says whether you are shown it too. "
                "Costs one to two cents and takes about half a minute."
            ),
            parameters=GENERATE_IMAGE_SCHEMA,
            run=generate_image,
            skill="images",
        ),
        ToolSpec(
            name="list_images",
            description=(
                "List every image in this conversation, oldest first, with the stored name to "
                "give generate_image - the user's uploads and the pictures you have made. Use "
                "it when you need the name of an image from an earlier turn."
            ),
            parameters=LIST_IMAGES_SCHEMA,
            run=list_images,
            skill="images",
        ),
        # The dashboards skill's one tool (research/0060). Writing and sharing a
        # dashboard are the code tools everyone already has; checking it is the only
        # thing new, and only a conversation making one needs it.
        ToolSpec(
            name="check_dashboard",
            description=(
                "Open a dashboard in a real browser, as the user will see it, and report every "
                "console error, uncaught exception and refused request - with a screenshot if "
                "you can see images. Call it after writing or changing a dashboard and before "
                "sharing it."
            ),
            parameters=CHECK_DASHBOARD_SCHEMA,
            run=check_dashboard,
            skill="dashboards",
        ),
        ToolSpec(
            name="read_pdf",
            description=(
                "Read a workspace PDF in batches of up to 50 physical pages. Saves numbered "
                "page text, a coverage manifest and a combined document in the workspace. "
                "Reuses saved readings. Sparse or scanned pages are OCR'd concurrently only "
                "when the photo-ocr group is enabled, sharing its 20-read turn budget. "
                "Returns saved paths and coverage; read those files before answering."
            ),
            parameters=READ_PDF_SCHEMA,
            run=read_pdf,
            skill=skills.ATTACHMENTS,
        ),
        # The skills mechanism (research/0039). Appended, like everything before them,
        # because the tool list is serialised ahead of the system prompt. These two
        # are the only always-on mention of skills besides the index in the preamble:
        # what a loaded skill adds arrives in a tool result, and later in the system
        # prompt, never in this array.
        ToolSpec(
            name="load_skill",
            description=(
                "Fetch one skill into this conversation: instructions, and any tools it "
                "carries, that are not in your prompt. Your instructions list the skills "
                "under '# Skills' and say when each is worth loading. It stays loaded for "
                "the rest of the conversation."
            ),
            parameters=LOAD_SKILL_SCHEMA,
            run=load_skill,
        ),
        ToolSpec(
            name="use_skill_tool",
            description=(
                "Call a tool that a skill carries. Loading a skill lists the tools it adds, "
                "what each is for and the arguments it takes; this is how you call them. "
                "Pass the tool's name and an arguments object. A tool cannot be called "
                "before the skill carrying it is loaded, so load the skill first."
            ),
            parameters=USE_SKILL_TOOL_SCHEMA,
            run=use_skill_tool,
        ),
    )
    + tuple(
        ToolSpec(t.name, t.description, t.parameters, getattr(nz, t.name), skill=nz_skill.NAME)
        for t in nz_skill.TOOLS
    )
    + tuple(
        ToolSpec(
            t.name, t.description, t.parameters, getattr(photo, t.name), skill=photo_skill.NAME
        )
        for t in photo_skill.TOOLS
    )
)


# The code environment's tools, kept apart from the tuple above because they are
# not always sent.
#
# Tool definitions are serialised ahead of the system prompt, so every tool here
# is paid for on every request to every model - including the conversations that
# never run code. 0019 measured what moving the tool list costs: a 14,188-token
# cache read became a 13,521-token cache *write*, about 12x. What is expensive is
# a list that varies *within* a conversation; two fixed variants across
# conversations each cache perfectly well. Hence a per-conversation toggle rather
# than one list for everything. See research/0023.
CODE_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="run_command",
        description=(
            "Run a shell command in this conversation's private workspace. The command starts "
            "in the workspace root, where the files are, so relative paths work and no `cd` is "
            "needed. Python, with polars, "
            "pyarrow, pypdf, python-docx and openpyxl, is installed, and `uv add <package>` "
            "installs anything else you need in a few seconds. Use this to inspect, "
            "transform and analyse files and data. "
            "The environment takes time to start the first time you use it in a conversation, "
            "so prefer answering directly when you already have what you need."
        ),
        parameters=RUN_COMMAND_SCHEMA,
        run=run_command,
    ),
    ToolSpec(
        name="write_file",
        description=(
            "Create or overwrite a file in the workspace. Prefer this over writing a file "
            "through the shell - it needs no quoting or heredoc, so content containing quotes, "
            "backslashes or backticks survives intact."
        ),
        parameters=WRITE_FILE_SCHEMA,
        run=write_file,
    ),
    ToolSpec(
        name="read_file",
        description=(
            "Read a text file in the workspace by line range: `limit` lines (500 by "
            "default) from line `offset`. Each call returns up to 30,000 characters, and a "
            "window longer than that loses its middle, so read a document whole by paging "
            "`offset` forward in windows that fit. The header says how many lines there are."
        ),
        parameters=READ_FILE_SCHEMA,
        run=read_file,
    ),
    ToolSpec(
        name="list_files",
        description="List the files in the workspace, or in one directory of it.",
        parameters=LIST_FILES_SCHEMA,
        run=list_files,
    ),
    # Appended last, after the four the sandbox has always had, so those keep
    # their position in the serialised block.
    ToolSpec(
        name="share_file",
        description=(
            "Give the user a download link to a file in the workspace. The workspace is "
            "private to you - a file you write is invisible to the user until you share "
            "it. Use this when the answer is data or a file rather than writing: a "
            "spreadsheet, a chart, a converted file - write it first, then share its path, "
            "and do not also paste its contents into your reply. Writing a person will "
            "read, edit or say aloud (a draft, letter, speech) goes in your reply; share a "
            "file of it as well only when asked, built from that same text. A dashboard "
            "(dashboards/<name>.html) is shown live instead of downloaded."
        ),
        parameters=SHARE_FILE_SCHEMA,
        run=share_file,
    ),
    # Appended after share_file for the same reason (research/0060).
    ToolSpec(
        name="edit_file",
        description=(
            "Change part of a file in the workspace by replacing one exact piece of text. "
            "Prefer this to rewriting a whole file with write_file for a small change: only "
            "the change is sent."
        ),
        parameters=EDIT_FILE_SCHEMA,
        run=edit_file,
    ),
    # Appended last, for the same reason (research/0074, R7). One cache turnover
    # for code-enabled conversations when it was added.
    ToolSpec(
        name="view_image",
        description=(
            "Look at an image in the workspace yourself: it is attached to the result. Use "
            "it for anything that is seen rather than read - highlighting, handwriting, "
            "layout, a diagram, a chart, what a photo shows. JPEG, PNG, GIF or WebP; an "
            "image inside a .zip or a PDF page has to be extracted to a file first (unzip "
            "with run_command)."
        ),
        parameters=VIEW_IMAGE_SCHEMA,
        run=view_image,
    ),
)

USE_SKILL_TOOL = "use_skill_tool"

# The registry as this app has it: the kit's tools, then the app's own after them
# (`use`, from `config.configure`), so the kit's keep their place in the serialised
# block. Until an app is configured, the kit's alone.
TOOLS: tuple[ToolSpec, ...] = KIT_TOOLS
TOOLS_WITH_CODE: tuple[ToolSpec, ...] = TOOLS + CODE_TOOLS

# Dispatch is over everything: a model that has been sent the code tools may call
# them, and one that has not cannot - but `run_tool` should never be the place
# that decides, or a stale tool call becomes an unknown-tool error instead of the
# real one. Filled in place, so a module that imported it sees the app's tools.
TOOLS_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS_WITH_CODE}


def use(app: config.AppConfig) -> None:
    """
    Register the app's own tools after the kit's (shared-tools 0010).

    A name of a kit tool the app offers is refused: one name would dispatch to one of
    the two and the model would be told about the other. A family the app does not offer
    leaves its names free (legal's own `web_search` and `fetch_url` need no sandbox,
    shared-tools 0011 D4); the app's tool is registered after it, so it is the one found.
    """
    global TOOLS, TOOLS_WITH_CODE
    offered = {t.name for t in KIT_TOOLS + CODE_TOOLS if t.offered}
    clashes = sorted({t.name for t in app.app_tools} & offered)
    if clashes:
        raise ValueError(f"The app's tools reuse names the kit has: {clashes}")
    TOOLS = KIT_TOOLS + tuple(app.app_tools)
    TOOLS_WITH_CODE = TOOLS + CODE_TOOLS
    TOOLS_BY_NAME.clear()
    TOOLS_BY_NAME.update({t.name: t for t in TOOLS_WITH_CODE})
    _sent.clear()


def display_table() -> dict[str, dict]:
    """The app's tools' names for the page (`static/js/tools.js` adds them to its own)."""
    return {spec.name: asdict(spec.display) for spec in TOOLS if spec.display is not None}


# The two lists actually sent: the registry minus the tools skills carry
# (research/0039) and minus the families this app does not offer (research/0007
# D10). Built once per app config and then handed out as the same objects: a list
# assembled per request would pass an equality check and still defeat the cache it
# exists to protect, so a test checks identity.
_sent: dict = {}


def tools_for(code_enabled: bool) -> tuple[ToolSpec, ...]:
    """
    The tool list for one conversation.

    Exactly two possible return values per app, both fixed. That is the property
    the prompt cache needs: each variant is byte-identical across every
    conversation that uses it, so each has its own warm cache rather than
    invalidating one another. **Neither varies with what the conversation has
    loaded**: a tool a skill carries is in neither list.
    """
    app = config.current()
    if _sent.get("app") is not app:
        plain = tuple(spec for spec in TOOLS if spec.skill is None and spec.offered)
        _sent.update(app=app, plain=plain, code=plain + CODE_TOOLS)
    return _sent["code"] if code_enabled else _sent["plain"]


def shown(call: ToolCall) -> ToolCall:
    """
    The call a reader should see: a `use_skill_tool` envelope unwrapped to the
    tool it stands for.

    For the timeline and the stored segments only, which are display - `run_tool`
    does its own unwrapping. Without this every deferred call would draw as
    "use_skill_tool" and the row for a logged limitation would say nothing about
    what happened. An envelope too malformed to unwrap is shown as it arrived.
    """
    if call.name != USE_SKILL_TOOL:
        return call
    inner_name = call.arguments.get("name")
    inner_arguments = call.arguments.get("arguments")
    if not isinstance(inner_name, str) or not isinstance(inner_arguments, dict):
        return call
    return ToolCall(id=call.id, name=inner_name, arguments=inner_arguments)


def as_sent(name: str, arguments: dict, offered: frozenset[str]) -> ToolCall | None:
    """
    A stored call as it has to be sent again, or None if this turn cannot send it.

    The inverse of `shown`, for replaying a past turn's tool work (research/0074,
    R2). A segment stores a deferred tool unwrapped, but the model was offered only
    `use_skill_tool`, so the replay wraps it back: a call naming a tool the request
    does not carry is a provider 400. For the same reason a call whose tool is not
    in `offered` - the code environment turned off since, a model with no tools, a
    tool retired - is not replayed. The id is the caller's; this sets a blank one.
    """
    spec = TOOLS_BY_NAME.get(name)
    if spec is not None and spec.skill is not None:
        if USE_SKILL_TOOL not in offered:
            return None
        return ToolCall(
            id="", name=USE_SKILL_TOOL, arguments={"name": name, "arguments": arguments}
        )
    if name not in offered:
        return None
    return ToolCall(id="", name=name, arguments=arguments)


def callable_names(context: "ToolContext") -> list[str]:
    """
    Every tool this conversation may call right now: the base set, plus the
    tools of the skills it has loaded - and never a tool from a skill it has not.
    Naming one would advertise something the model then could not call.
    """
    names = [spec.name for spec in TOOLS_WITH_CODE if spec.skill is None and spec.offered]
    groups = tool_groups.enabled(context.tool_groups, context.username)
    loadable = {s.name for s in skills.visible(groups, context.user_id)}
    for name in context.skills:
        if name in loadable:
            names.extend(skills.SKILLS_BY_NAME[name].tools)
    return names


def _gate(spec: ToolSpec, arguments: dict, context: "ToolContext") -> str:
    """
    Why a deferred tool may not run yet, as text for the model, or "" to let it.

    Two refusals. A tool of a skill that is *not* loaded is answered with that
    skill's body, which loads it - the round trip is the same as telling the model
    to load it, and this way the instructions are in front of it when it calls
    again. Arguments the schema does not allow are named, because the provider
    did not see this schema and nobody else is checking.
    """
    allowed = config.current().skill_allowed
    if (
        not spec.offered
        or (
            spec.skill in tool_groups.GROUPS
            and spec.skill not in tool_groups.enabled(context.tool_groups, context.username)
        )
        or (allowed is not None and not allowed(context.user_id, spec.skill))
    ):
        return "This tool is not available in this conversation."
    if spec.skill not in context.skills:
        body = load_skill(spec.skill, context)
        return (
            f"`{spec.name}` is carried by the `{spec.skill}` skill, which was not loaded. "
            f"It is loaded now, so call `{spec.name}` again. Here is what it says:\n\n{body}"
        )
    problem = check_arguments(spec.name, spec.parameters, arguments)
    return f"Error: {problem}" if problem else ""


def run_tool(call: ToolCall, context: "ToolContext") -> ToolResult:
    """
    Run one tool call and return its result, ready to send back to the model.

    Every failure here becomes a result string rather than an exception. This is
    a real boundary in the sense the project's convention means: a tool that
    fails is an ordinary, expected outcome that the model can read and respond to
    (retry, try another URL, tell the user), whereas letting it propagate would
    abort a turn the user has already partly paid for. The exception is still
    logged in full.
    """
    spec = TOOLS_BY_NAME.get(call.name)
    # A tool from a family this app does not offer is not one it has: its name was
    # never sent, so a call naming it is the model guessing, like any unknown name.
    if spec is not None and spec.skill is None and not spec.offered:
        spec = None
    if spec is None:
        # Models do occasionally invent tool names. Saying so is more useful
        # than a 500, and the model usually corrects itself.
        logger.warning("Model called unknown tool %r", call.name)
        return ToolResult(
            call_id=call.id,
            name=call.name,
            content=f"Error: no tool named {call.name!r}. Available tools: "
            + ", ".join(callable_names(context)),
            failed=True,
        )

    if spec.skill is not None:
        refusal = _gate(spec, call.arguments, context)
        if refusal:
            return ToolResult(call_id=call.id, name=call.name, content=refusal, failed=True)

    logger.info("Running tool %s with %s", call.name, json.dumps(call.arguments)[:200])

    # Every tool is handed the turn's context after the model's own arguments.
    arguments = {**call.arguments, "context": context}
    if spec.skill is not None:
        arguments = {k: v for k, v in arguments.items() if v not in (None, "")}

    # Wrong or missing arguments are the model's mistake, and one it can fix, so
    # they are checked against the signature before the call. Catching the
    # TypeError the call itself raised used to do this job, and also caught every
    # TypeError from a bug *inside* a tool - reported to the model as bad
    # arguments, logged as a warning with no traceback.
    try:
        inspect.signature(spec.run).bind(**arguments)
    except TypeError as exc:
        logger.warning("Bad arguments for tool %s: %s", call.name, exc)
        return ToolResult(call_id=call.id, name=call.name, content=f"Error: {exc}", failed=True)

    # Cleared before the run rather than after: a tool that queued a picture
    # and then raised must not hand it to the next result.
    context.returned_images.clear()
    context.failures.clear()
    try:
        content = spec.run(**arguments)
    except Exception as exc:
        logger.exception("Tool %s failed", call.name)
        return ToolResult(
            call_id=call.id,
            name=call.name,
            content=f"Error: {call.name} failed: {exc.__class__.__name__}: {exc}",
            failed=True,
        )

    return ToolResult(
        call_id=call.id,
        name=call.name,
        content=content,
        images=tuple(context.returned_images),
        failed=bool(context.failures),
    )
