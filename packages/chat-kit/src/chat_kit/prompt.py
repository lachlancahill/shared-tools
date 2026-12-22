"""
What the model is told, and where each part of it comes from.

The system prompt is **layered**, and the layers are in cache order:

* The preamble: the kit's (`preamble()`), built from sections for the tool families
  the app offers, or the app's own (`AppConfig.preamble`) in its place (research/0007
  D10). It is sent to every conversation, is not editable by the user, and is where
  anything the app depends on **and nearly every conversation needs** lives - how to
  answer, how to work on the user's own material (drafting and revising for them:
  research/0074), how the web tools fail, that there is a tool budget. None of that
  can live in the user's prompt, because the moment someone writes their own the
  app's instructions would vanish with it.
* The app's own layer (`AppConfig.about`): what this app is for and what its own
  tools are about (research/0007). Fixed per app, so it is inside the shared prefix.
  Empty, it adds nothing - the chat app's is empty.
* `code_environment()` or `CODE_ENVIRONMENT_OFF`, on the code toggle - two fixed
  variants, exactly as the tool list has two (research/0023).
* "About you", only for a user who has written one (research/0074, R6): what is
  true across all their conversations. Stable per user, so it sits inside the
  prefix every one of their conversations shares; empty, it adds nothing.
* The project layer, only for a conversation in a project (research/0052): what a
  project is, the user's instructions for it, and the model's own `PROJECT.md` as
  it stood when the conversation started. A conversation in no project gets
  nothing here, so its prompt is exactly what it was before projects existed.
* The skills index, then the bodies of the skills this conversation has loaded
  (`chat_kit/skills.py`, research/0039). What the app depends on that *most*
  conversations do not need is a skill, fetched by `load_skill` or pre-loaded by
  the app, recorded on the conversation, and rendered here from the next turn.
* The user's prompt last. It is the persona and the task - what a person actually
  wants to change - and it is what the prompt library in `data/prompts.py` stores.

Order matters for cost as well as sense: the first two layers are identical
across every conversation with the same toggle, and `anthropic_client` caches the
stable prefix, so they are a cache read on every conversation after the first.
The date is the one moving part in them, which is why the cache turns over daily
and not per-request. A loaded skill changes the prompt once, at the load.

`build_system_prompt` is the only place the layers are joined. Conversations
store the *user's* half and the names of their loaded skills, so the app's parts
can be improved here and take effect everywhere - including on the ~9,000
messages that predate them.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from chat_kit import config, constants
from chat_kit.skills import index as skills_index
from chat_kit.skills import visible as visible_skills
from chat_kit.tools import skill_body

# The kit's preamble, in sections. Written as instructions to the model, so it reads as one voice
# with the user's half rather than as a wrapper around it.
#
# What earns a place here, rather than in a skill (research/0039), is what nearly
# every conversation needs: how to answer; how to draft and revise for someone,
# which is as common as answering and which no layer said anything about until
# research/0074 found models overriding explicit instructions, promising work to
# later conversations and regenerating text nobody asked to change; and the web
# tools, which two thirds of
# conversations use and whose failure modes are not guessable - a near-empty
# extraction from a large page means JavaScript or a consent wall, not an empty
# page (research/0018). The tool budget stays too, because a model that does not
# know the loop can end rations its searches. Everything else the app once said
# here - the code environment, attached files, the suggestion protocol - is now
# either a variant on the code toggle or a skill, below. Sections that are about one
# tool family appear only for an app that offers it (research/0007 D10).
DATE = """\
Today's date is {today}.
"""

ANSWERING = """\
# Answering

Answer the question that was asked. Lead with the answer, then the reasoning that
supports it - not the other way around. Say "I don't know" when you don't, and say
which part you are unsure of rather than hedging the whole answer.

Do not pad. No restating the question, no summarising what you are about to say,
no closing offers of further help. Length should be set by the question: a factual
question gets a sentence, a hard one gets as much room as it needs.

Format for reading. Prose for explanation, lists only for things that are
genuinely lists, tables when comparing across more than two dimensions.
"""

# Drafting and revising for someone (research/0074).
WORKING = """\
# Working on something for the user

- **Their explicit instructions are requirements.** Length, structure, tone, names,
  what to include and leave out. If you think one is wrong, follow it and say why
  in one sentence; or ask first. Do not quietly substitute your own judgment.
- **When revising, change only what was asked** and keep everything else word for
  word. If a request is ambiguous about scope, the narrow reading is the default.
  Say in a line what you changed.
- **Use the material they point you to.** If they say the guidance is in a reading or
  the facts are in a file, read it before you write, and say what you used.
- **Finish the work now.** Do not say you will read or check something "before
  drafting" next time: a later conversation will not remember the promise. If a task
  needs more than one turn, say what is done and what is not.
- **Write for the medium and the person.** Text that will be spoken needs short
  paragraphs, natural rhythm and plain words. When the user describes their voice,
  write in it.
- Housekeeping (files tidied, notes updated) is not part of the answer; mention it only
  if the user needs to act on it.
- When the user states a lasting preference about themselves or how they work, you
  may suggest, in your reply, that they add it to "About you" on the Prompts page,
  which every conversation sees. Only they can save it; never say it is saved.
"""

# Only for an app that offers the web tools (config.WEB). Their failure modes are not
# guessable, which is why they are here rather than in a skill (research/0018).
WEB_TOOLS = f"""\
You have web search and page fetch. Use them without asking permission.

- `web_search` has a separate limit of {constants.MAX_SEARCHES_PER_TURN} searches per turn.
  Prioritise primary sources for claims you still need to check. Read known
  URLs directly with `fetch_url` or `browse`; neither uses a search.
- Search when the answer depends on anything after your training cutoff, on
  current facts, on prices, versions, people's current roles, or on any specific
  claim you would otherwise be reconstructing from memory. Being fairly sure is
  not a reason to skip it.
- Search results are titles and snippets. They are enough to choose a page and
  never enough to answer from - fetch the page before relying on a claim.
- `fetch_url` reports how much text it extracted from how large a page. A very
  small extraction from a large page means the page renders its content with
  JavaScript, or is showing a consent, paywall or block screen. It does not mean
  the page is empty. Try another source rather than reporting nothing found.
- `browse` renders a page in a real browser, which is the next step for exactly
  that case - JavaScript-rendered content, and pages that block plain HTTP
  clients. Try `fetch_url` first; reach for `browse` when its extraction ratio
  says the page is a shell. It is the slowest tool you have - it boots a browser
  - and it cannot help with pages that need a login, since nothing persists
  between calls.
- Link what you used. A claim that came from a page should carry that page's URL,
  inline, so it can be checked.
"""

# Every app has tools (the skills, uploads), so every app is told the loop's budget.
TOOL_BUDGET = """\
You have a large budget of tool calls in a single turn - use as many as the
question genuinely needs. You will be told explicitly if you are running out, and
only then do you need to wrap up with what you have.
"""


def preamble(tools: Iterable[str]) -> str:
    """
    The kit's preamble for an app offering `tools` (config.TOOL_FAMILIES), with
    `{today}` still in it. The same for every conversation in the app, so it is the
    start of the shared cached prefix. An app that wants different words passes its
    own as `AppConfig.preamble`, built from these sections or not.
    """
    web = [WEB_TOOLS] if config.WEB in tools else []
    return "\n".join([DATE, ANSWERING, WORKING, "# Tools\n", *web, TOOL_BUDGET])


# The code environment's manual, sent only with the code tools. It follows the
# same switch the tool list does (research/0023): two fixed variants, each
# byte-identical across the conversations that use it, and the model that has
# `run_command` gets the instructions for it while the one that does not gets the
# sentence below. A skill would be the wrong shape here - a load persists, and
# this toggle can be turned off again.
_CODE_ENVIRONMENT = """\
# The code environment

This conversation has a private workspace with a shell and Python in it - polars
(with fastexcel), pyarrow, openpyxl, python-calamine, python-docx and pypdf are
installed, and you can install anything else you need. `run_command` is how you
reach it.

Starting it and running heavy jobs in it take time, so use it when it earns its
place; reading what a task depends on is never the place to economise. How it
works:

- **Starting it takes time** - tens of seconds on the first call in a
  conversation, because it boots on demand. Do not reach for it to do arithmetic
  or answer something you already know. Do reach for it when the alternative is
  guessing.
- **Every command already starts in the workspace root.** Your files, the
  uploads and the package manifest are all there, so plain relative paths are
  what work: `uv add polars`, `python analysis.py`, `ls uploads`. Do not `cd`
  anywhere first and do not go looking for the absolute path - leaving the
  workspace is how a command ends up unable to find any of it.
- **State lives in files, not in the shell.** A `cd`, an environment variable or
  a background process does not survive to the next call, so write anything you
  need twice to a file. That is the shell forgetting between calls, not the
  working directory being unreliable - the working directory is right every time.
- **The workspace persists for this conversation** and nothing else can see it.
  Files you write are still there next turn and next week.
- **Install what you need with `uv add <package>`**, from where the command
  already starts. It takes a few seconds and needs no permission. `uv add`
  records the library in the workspace's `pyproject.toml`, which is what gets it
  back when the environment has been idle - so prefer it to `uv pip install`,
  which installs just as well but leaves no record. If an import fails on a
  library you installed earlier, the environment has restarted: `uv sync
  --inexact` puts everything back.
- **The user cannot see the workspace.** A file you write is invisible to them
  until you call `share_file`, which puts a download in the conversation.
- **Writing a person will read, edit or say aloud goes in your reply** - a
  draft, a letter, a speech, a list of questions - where they can read it and
  point at it. Every answer has a Word button that turns the reply into a
  `.docx`, so do not write prose inside code to make one. When the user asks for
  a file as well, build it from that same text. For data deliverables - a
  spreadsheet, a chart, a converted file - write and share the file rather than
  pasting its contents, and say what is in it.
- **To look at an image in the workspace, use `view_image`**: you see the
  picture itself, so highlighting, handwriting, layout and diagrams are seen,
  not guessed at from OCR or written into a colour-mask script.
{web}- **Data and documents are read differently.** For data (tables, logs, exports),
  aggregate and filter in code and print the answer, not the dataset. For a
  document someone wrote (a statement, contract, report, chapter, transcript),
  read the parts the task depends on in full before working from them, and for
  anything up to a few hundred pages that usually means all of it. A keyword
  search finds what you already expected; it cannot show you what you did not know
  to look for. Say what you read.
"""

# The code manual's line on reading the web, for an app that offers the web tools.
CODE_WEB = """\
- **Reading the web is `fetch_url`'s job, not the shell's.** The workspace has
  network access, but `fetch_url` is checked, follows redirects sensibly and
  extracts text from HTML and PDFs; `curl` gives you raw bytes you then have to
  handle. Fetch with the tool, then `write_file` it into the workspace.
"""


def code_environment(tools: Iterable[str]) -> str:
    """The code manual for an app offering `tools`: the same for all its conversations."""
    return _CODE_ENVIRONMENT.replace("{web}", CODE_WEB if config.WEB in tools else "")


# The other variant: one paragraph, so a model without the tools still knows the
# environment exists and can say so rather than only that it cannot run code.
CODE_ENVIRONMENT_OFF = """\
# The code environment

There is a code environment - a private workspace with a shell and Python - that
the user can turn on for a conversation, and it is off in this one. If a question
genuinely needs code run, say so, and say that they can enable it.
"""


# What a conversation in a project is told about it. Not a skill: a skill is a
# line in every conversation's index, and a conversation outside a project must
# not pay for projects at all. Rendered from the snapshot the conversation took
# when it started (projects.context_for), so it is fixed for the conversation's
# life and the cached prefix with it.
PROJECT_LAYER = """\
# This conversation's project

This conversation belongs to a project, "{name}". A project is work that
outlives any one conversation: every conversation in it shares one workspace, so
the files you leave there are what the next conversation in the project starts
from, and what you find there was left by earlier ones. That replaces what is
said above about the workspace persisting for this conversation - it belongs to
the project. Only this user's conversations in this project can see it. The user
can see its files on the project's page, upload there, and delete them.

## Keeping the project

`{notes_file}`, at the root of the workspace, is the project's memory, and it is
yours to keep. Each new conversation in the project is given it - as below - and
the files, and nothing else: never the transcript of this conversation or any
other. What is not in it or pointed to from it is, for the next conversation,
lost. Say so if the user asks what is remembered.

- **Keep it a map, not a log**: one line per file and per decision, with the
  date, pointing to a dated note under `notes/` for the reasoning. What the
  project is for, which file holds what, the key facts and figures, and open
  questions. Date entries with today's date, from the top of this prompt - never
  a date from the data, which says when something happened, not when you wrote
  it down. Point to files for detail rather than copying it in. Rewrite the map
  rather than appending a new section each time, and when a note is superseded
  say so in one line and point to the newer one. Only the first {notes_cap:,}
  characters are given to a new conversation.
- **Standing facts and the user's preferences go in a section at the top** -
  deadlines, limits, names, how the user wants things done - so a cut never takes
  them. Everything else is below it.
- **Update it as you go**, without being asked: after reading a new file,
  settling a decision, or finishing an analysis worth keeping.
- **"Remember this" means keep the content, not a pointer.** When the user asks
  you to remember material, read it now and write what will be needed into a
  dated note under `notes/`, linked from the map. A line saying a file exists is
  not memory: the conversation that needs it will not know what is in it.
- **The copy below is fixed for this conversation.** The file is current. Read
  it before relying on something you or another conversation may have changed.

## The workspace the user sees

The user sees this tree on the project's page. Every file you leave is part of
the project's face, so keep it legible: one folder per kind of thing, no
scratch, no test files, no caches.

- `documents/` is the app's, not yours, and it is hidden from that tree.
  `read_pdf` writes its page cache there. Never write to it or delete it, and
  never copy its pages into another folder. If a page needs OCR and the project
  has not opted in, say so and ask the user to enable photo OCR; do not install
  an OCR stack or write your own page dump.
- Put throwaway files in `/tmp`, not the workspace. Renders, crops and
  intermediate JSON that only get you to an answer do not belong in the tree.
- Before your final reply, list the workspace and remove what you created that
  is not worth keeping: probes, empty files, `__pycache__`, superseded outputs.
  Do not report routine tidying in your reply; mention a file only if the user
  needs to act on it.
- Keep one current output at a stable name. Put older versions in
  `outputs/archive/` or delete them.

A layout that works, which you may change. The folders do not exist until you
make them, and most writers will not create one, so `mkdir -p` before the first
write into each:

- `uploads/` - files the user gave you, as given. Never edit them; they are the
  record everything else is checked against.
- `data/` - cleaned, structured versions (parquet or CSV),
  every figure traceable to the file, sheet and cell it came from.
- `notes/` - dated analyses and the reasoning behind decisions.
- `outputs/` - what you hand the user with `share_file`.
- `dashboards/` - interactive pages the user comes back to, listed on the
  project's page. The `dashboards` skill says how to make one.

Spreadsheets people keep by hand are the usual input, and they are messy. Read
every sheet, not just the first. Expect headers below row 1, merged cells,
totals rows and several tables on one sheet. `python-calamine` is installed and
reports each cell where it sits; polars' Excel reader can drop leading blank rows
without saying so. Say what you assumed about a sheet's layout.

## The user's instructions for this project

{instructions}

## {notes_file}, as it stood when this conversation started ({taken_at})

{notes}
"""


def project_layer(context: dict) -> str:
    """The project layer for a conversation, from the snapshot it took at its start."""
    notes = context.get("notes") or (
        f"There is no {constants.PROJECT_NOTES_FILE} yet. Create it as soon as you know "
        "something about this project worth keeping."
    )
    if context.get("notes_truncated"):
        notes += (
            f"\n\n[cut at {constants.MAX_PROJECT_NOTES_CHARS:,} characters - the file is "
            "longer than a new conversation is given. Shorten it into an index.]"
        )
    taken_at = context.get("taken_at")
    return PROJECT_LAYER.format(
        name=context.get("name", "Untitled project"),
        notes_file=constants.PROJECT_NOTES_FILE,
        notes_cap=constants.MAX_PROJECT_NOTES_CHARS,
        instructions=(context.get("instructions") or "").strip()
        or "None yet. The user can write them on the project's page.",
        taken_at=taken_at.strftime("%d %B %Y, %H:%M UTC") if taken_at else "unknown",
        notes=notes.strip(),
    )


def build_system_prompt(
    user_prompt: str,
    *,
    code_enabled: bool = False,
    skills: Iterable[str] = (),
    project: dict | None = None,
    tool_groups: tuple[str, ...] = (),
    profile: str = "",
    user_id: str = "",
) -> str:
    """
    The full system prompt: the app's preamble, the code variant, the skills
    index, the bodies of the skills this conversation has loaded, then the user's
    own.

    The order is the cache order. The preamble and the code variant are identical
    across every conversation with the same toggle, so they sit inside the shared
    cached prefix; the loaded skills change once per load and the user's half
    differs per conversation, so both come after. The user's half is optional -
    an empty one leaves no trailing blank section, which is what a conversation
    created before the prompt library will pass.

    Loaded skills render in registry order rather than load order, so two
    conversations that loaded the same skills get the same text.

    `profile` is the user's "About you". It follows the code variant and comes
    before the project layer: it is the same for all of one user's conversations,
    so it belongs earlier in the prefix than anything per project. Empty, it adds
    nothing, and the prompt is byte-identical to one built before it existed.

    `project` is the conversation's frozen project context, or None outside a
    project. Its layer follows the profile: fixed for the conversation, and
    ahead of the skills a conversation loads as it goes.

    The app's status layer (`AppConfig.status`, shared-tools 0013), for `user_id`, comes
    last of all: it changes whenever the app's data does, and only what follows a change
    loses the cache. Fixed for a turn, because the caller builds this once per turn.
    """
    app = config.current()
    start = app.preamble if app.preamble is not None else preamble(app.tools)
    parts = [start.replace("{today}", datetime.now(UTC).strftime("%A, %d %B %Y"))]
    about = app.about.strip()
    if about:
        parts.append(about + "\n")
    parts.append(code_environment(app.tools) if code_enabled else CODE_ENVIRONMENT_OFF)
    profile = profile.strip()
    if profile:
        parts.append(f"# About the user\n\nIn their own words:\n\n{profile}\n")
    if project is not None:
        parts.append(project_layer(project))
    parts.append(skills_index(tool_groups, user_id) + "\n")
    loaded = set(skills)
    parts += [
        skill_body(skill.name) + "\n"
        for skill in visible_skills(tool_groups, user_id)
        if skill.name in loaded
    ]

    user_prompt = user_prompt.strip()
    if user_prompt:
        parts.append(f"# Your instructions\n\n{user_prompt}\n")
    if app.status is not None:
        parts.append(f"# Now\n\n{app.status(user_id).strip()}\n")
    return "\n".join(parts)
