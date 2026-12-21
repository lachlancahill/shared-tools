"""
All configuration for the chat kit, as constants.

What differs by deployment (project, database, buckets, secrets, the admin) comes from
the environment, set by each app (research/0007, D8): locally its main.py sets defaults,
on Cloud Run its service shape does. What differs by app is `config.AppConfig`. The rest
is behaviour, the same for every app.

Google Secret Manager is the single source of truth for every secret. There are
two ways they reach this module, and which one applies is decided by where we
are running:

* On Cloud Run, `--set-secrets` (see deploy.sh) injects them as environment
  variables before the process starts. Nothing here has to fetch anything, so
  production carries no Secret Manager dependency and pays no cold-start cost
  for it.
* Locally, they are fetched from Secret Manager directly, using the developer's
  own Application Default Credentials.

The point of fetching locally rather than keeping a .env file is that a copied
secret goes stale the moment a key is rotated - which is exactly what happened
on 2026-07-18, producing a confusing 401 from a provider. There is now no second
copy to drift.
"""

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

# The package itself: its templates, static files and chat-ui's modules live here.
PACKAGE_DIR = Path(__file__).resolve().parent

# Cloud Run always sets K_SERVICE, and always serves over HTTPS. Its absence
# means we are running locally over plain HTTP.
#
# This gates two things: the Secure flag on cookies (a browser refuses to store
# a Secure cookie over HTTP, which silently breaks the session and therefore
# CSRF), and whether secrets are already in the environment or must be fetched.
IS_HTTPS_DEPLOYMENT = bool(os.environ.get("K_SERVICE"))

# The app's own project: its Firestore, its buckets, and where secrets are read from.
GOOGLE_CLOUD_PROJECT = os.environ["GOOGLE_CLOUD_PROJECT"]

# Which Firestore database to talk to. The chat app's is `chat-us`, in us-central1 beside
# its services (its research/0036); an app with only the default database leaves it unset.
FIRESTORE_DATABASE = os.environ.get("FIRESTORE_DATABASE", "(default)")

# Lachlan's ChatGPT plan connection (research/0072): one sign-in shared with his
# other apps, in a database of its own outside this project. llm/plan.py reads it.
PLAN_PROJECT = "llm-catalogue"
PLAN_DATABASE = "chatgpt-plan"
PLAN_DOCUMENT = "chatgpt_plan/connection"


def _fetch_from_secret_manager(name: str) -> str:
    """
    Read one secret's latest version from Secret Manager.

    Only used for local development, so the client library is a dev dependency
    and is imported lazily - a production image neither ships nor imports it.
    """
    from google.cloud import secretmanager

    client = secretmanager.SecretManagerServiceClient()
    path = f"projects/{GOOGLE_CLOUD_PROJECT}/secrets/{name}/versions/latest"
    return client.access_secret_version(name=path).payload.data.decode().strip()


def _secret(name: str, *, required: bool) -> str:
    """
    Resolve one secret from the environment, falling back to Secret Manager.

    An environment variable always wins, which keeps Cloud Run fast (its secrets
    are already there) and lets tests and one-off overrides work without
    touching the network.
    """
    value = os.environ.get(name)
    if value:
        return value

    if not IS_HTTPS_DEPLOYMENT:
        try:
            value = _fetch_from_secret_manager(name)
        except Exception as exc:
            if required:
                raise RuntimeError(
                    f"Could not read required secret {name!r} from Secret Manager in "
                    f"project {GOOGLE_CLOUD_PROJECT!r}. Run "
                    f"`gcloud auth application-default login`, or set {name} in the "
                    f"environment to override."
                ) from exc
            # An optional provider key that is absent is a normal state: that
            # provider's models are simply not offered.
            logger.info(
                "No %s configured (%s); its models will be hidden", name, exc.__class__.__name__
            )
            return ""
        os.environ[name] = value
        return value

    if required:
        raise RuntimeError(
            f"Required secret {name!r} is not set. On Cloud Run it must be listed "
            f"in --set-secrets; see scripts/deploy.sh."
        )
    return ""


# --- Secrets ---
SECRET_KEY = _secret("FLASK_SECRET_KEY", required=True)


def invitation_secret() -> str:
    """The signup code. Read only by a password app: an IAP app has no signup page."""
    return _secret("ACCOUNT_CREATION_SECRET", required=True)


# An IAP app run locally has no IAP in front of it, so nobody's header arrives: this
# address stands in for it. Ignored on Cloud Run, where only IAP may say who is asking.
LOCAL_IAP_EMAIL = "" if IS_HTTPS_DEPLOYMENT else os.environ.get("LOCAL_IAP_EMAIL", "").lower()

# Provider API keys. Only providers with a key configured are usable; the model
# list is filtered accordingly at startup so the UI never offers a model we
# cannot actually call.
PROVIDER_API_KEYS = {
    "openai": _secret("OPENAI_API_KEY", required=False),
    "anthropic": _secret("ANTHROPIC_API_KEY", required=False),
    "deepinfra": _secret("DEEPINFRA_API_KEY", required=False),
    "together": _secret("TOGETHER_API_KEY", required=False),
}

# Lachlan's Claude plan, from `claude setup-token` (shared-tools research/0024). Tried before
# the Anthropic key, which stays required: the plan has limits and the key takes over.
CLAUDE_PLAN_TOKEN = _secret("CLAUDE_PLAN_TOKEN", required=False)

# The web search provider's key. Search used to run through a self-hosted
# SearXNG sidecar and needed no key at all; every engine it proxied is now
# blocked or CAPTCHA'd from GCP egress, so web_search calls the Brave Search API
# instead (research/0028).
#
# It lives in the app, not the tools service, for the two reasons that
# reinforce each other: web_search is the commonest tool call, so it should not
# pay a tools-service cold start, and it carries a credential, which belongs
# where every other credential already is (research/0014). Optional so that a
# misconfigured deployment degrades to "search unavailable" rather than taking
# the whole app down with it.
BRAVE_API_KEY = _secret("BRAVE_API_KEY", required=False)

# The endpoint web_search calls. Brave is the only major search API backed by an
# independent index rather than a Google/Bing reseller, which is the privacy
# property it was chosen for - queries are never funneled to Big Tech.
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
USD_PER_WEB_SEARCH = 5 / 1000

# --- Authorisation ---
# There is exactly one admin, so the whole authorisation mechanism is this
# setting. No role, no is_admin field on the user document, no per-user grants -
# none of that is needed for a single person (chat research/0008). Usernames are
# stored lowercased, so it is lowercased here. Empty: nobody is an admin.
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").lower()
# Tool groups limited to named accounts, as {group: lowercase usernames}. A group not
# listed is open to every account, and each user still opts in per project. Nothing is
# limited today; this is the one place to limit a group later (research/0062).
TOOL_GROUP_USERS: dict[str, frozenset[str]] = {}

# --- Chat behaviour ---
# The system prompt itself lives in chat_kit/prompt.py, not here: it is two
# layers of prose rather than a setting, and the app's half carries instructions
# the tool loop depends on.
DEFAULT_TEMPERATURE = 0.0

# How many prompts one user may keep in their library. A ceiling rather than a
# design constraint - the picker is a dropdown, and a hundred entries in a
# dropdown is a filing system nobody asked for.
MAX_SAVED_PROMPTS = 50
MAX_PROMPT_NAME_CHARS = 60
MAX_PROMPT_CHARS = 20_000

# --- Projects (research/0052) ---
# A ceiling, not a design constraint, for the same reason as the prompt library:
# the sidebar lists them all.
MAX_PROJECTS = 50
MAX_PROJECT_NAME_CHARS = 80
# The project's instructions are the user's own words about what the project is
# for, and they enter the system prompt of every conversation in it.
MAX_PROJECT_INSTRUCTIONS_CHARS = 20_000

# The one file in a project's workspace the app depends on: the model's own index
# of what the project holds, read into each new conversation's system prompt.
PROJECT_NOTES_FILE = "PROJECT.md"
# How much of it is read in: about 10,000 tokens, read from the cache at a
# tenth of the price or less after the first turn. Past this the file is cut and
# the model is told so - the cap is also stated in the prompt, so it can keep the
# file an index rather than a diary. It was 12,000, "chosen, not measured", and
# 10 of the 19 conversations research/0074 audited started from a cut file: the
# model added at the top, so what fell off was the oldest standing facts. The
# layer now tells it to keep those in a section at the top as well.
MAX_PROJECT_NOTES_CHARS = 40_000

# The largest Word document the file viewer converts to text (research/0074, R3).
# The viewer itself stops at 5 MB; a Word file that size is mostly pictures.
MAX_DOCX_PREVIEW_BYTES = 20_000_000

# "About you" (research/0074, R6): what a user says is true across all their
# chats - their role, their voice, how they like to work. It is in every
# conversation's system prompt, after the code variant, so it is part of the
# cached prefix each of their conversations shares. A few paragraphs, not a
# document.
MAX_PROFILE_CHARS = 4_000

# --- Dashboards (research/0060) ---
# An interactive page the model writes into the workspace and the app serves
# inside a sandbox: `dashboards/<name>.html`, plus `dashboards/<name>.json` for
# its data. One flat folder, so a dashboard is named by one word and a project
# can list its own without walking the tree.
DASHBOARD_FOLDER = "dashboards"
# The page and its data together. Both are read whole into memory to be served,
# so this is a ceiling on that, set well above a real dashboard (a few hundred
# KB of data covers decades of monthly figures) and well below the container.
MAX_DASHBOARD_BYTES = 10_000_000

# Characters per token, for estimating whether a conversation still fits the
# model's window (ModelSpec.context_tokens) before a turn is sent. Deliberately
# low: English prose runs nearer four, but code, JSON and non-English text run
# denser, and the clinic app measured 3.38 bytes a token at the least dense on its own
# stored threads. Under-estimating here refuses a turn early, which is the
# direction to be wrong in - over-estimating is a provider 400 mid-answer.
# See research/0046.
CHARS_PER_TOKEN_ESTIMATE = 3

# How many conversations the sidebar loads at a time. The 2026-07-18 migration
# brought ~1500 conversations per user; listing them all cost ~350 ms of
# Firestore per page load and as many DOM nodes. "Load more" pages through the
# rest.
CONVERSATION_PAGE_SIZE = 100

# --- Attachments ---
# Files are recognised by their *content*, not their extension. The previous
# design matched an 18-entry extension allowlist and silently dropped everything
# else - which is every PDF, every Office document, and every extensionless file
# (Makefile, Dockerfile, .gitignore). See research/0023 and chat_kit/attachments.py.

# The largest single file accepted, measured on the raw bytes. Files go straight
# from the browser to a GCS staging object, so this is no longer bounded by Cloud
# Run's 32 MiB request limit (research/0069). The total below is what keeps one
# message's workspace and upload cost sane, and one file may still use all of it.
MAX_ATTACHMENT_BYTES = 200_000_000

# How many files one message may carry, and how many raw bytes in total.
#
# The browser uploads each file directly to GCS, so the request itself carries
# only names and upload ids. The total is enforced when the message is sent, by
# summing the staged objects, and again before they are copied into the
# workspace. Ten 200 MB files would fill a workspace several times over, so this
# is the binding cap rather than the count.
MAX_ATTACHMENTS = 10
MAX_TOTAL_ATTACHMENT_BYTES = 200_000_000

# The old base64 path is kept only for a local run with no WORKSPACE_BUCKET:
# there is nowhere to upload directly, so the browser inlines the bytes. It is
# still under Cloud Run's 32 MiB request limit, and deliberately much smaller
# than the direct-upload cap.
MAX_INLINE_ATTACHMENT_BYTES = 20_000_000
MAX_INLINE_REQUEST_BYTES = MAX_INLINE_ATTACHMENT_BYTES * 4 // 3 + 1_000_000

# Files larger than this are not downloaded into the chat container to be
# previewed. Their first bytes are read to identify them, the note says what they
# are, and the model reads the original from the workspace with `read_pdf`, the
# photo reader or the code environment. A 200 MB PDF parsed by pypdf inside the
# request is the memory spike this avoids (research/0069).
MAX_ATTACHMENT_PREVIEW_BYTES = 50_000_000
ATTACHMENT_HEAD_BYTES = 65_536

# How much a user may leave waiting in the staging prefix. An abandoned upload is
# deleted by the bucket's lifecycle rule after a day; this bounds what one user
# can park there before then, so 200 MB files cannot be used as free storage.
MAX_STAGED_BYTES = 2_000_000_000

# How much *extracted text* is kept, per file and across one message, in
# characters. Truncation happens here, on character boundaries after decoding -
# the previous code sliced raw bytes before decoding, so the cut landed
# mid-codepoint, UnicodeDecodeError fired and the whole file was discarded.
#
# 150,000 characters is ~37,500 tokens, which is a defensible share of any
# model's window. It is also the cap that keeps the stored user message inside
# Firestore's hard 1 MiB document limit: worst-case 4-byte characters put the
# ceiling at ~600 KB, leaving room for the message the user actually typed.
# Without a *total* cap, two attachments could exceed 1 MiB and the write raised
# before the SSE stream ever opened.
MAX_ATTACHMENT_CHARS = 100_000
MAX_TOTAL_ATTACHMENT_CHARS = 150_000

# The most a message's own words may be, typed and pasted together, in bytes. They
# are stored whole in a Firestore document, whose limit is 1 MiB, beside up to
# 150,000 characters of attachments. Refused before anything is sent rather than
# cut: a paste is the user's words, and is never shortened (research/0075, D19).
MAX_MESSAGE_BYTES = 600_000

# When the code environment is on, an uploaded file is also written to the
# conversation's workspace as raw bytes - so above this many characters, a *data*
# file (JSON, a delimited table: `attachments._is_data`) is sent as a preview and
# the path instead of its whole text. That is 0023's rule applied to uploads: a
# table goes where the model can aggregate it, and only the answer enters the
# context.
#
# It applies to data only. It was first applied to every file, "chosen, not
# measured", and research/0074 found what that did to documents: a 66,000-
# character casefile arrived as a 2,000-character preview, and every turn
# afterwards read it by keyword - 6% of it at the median. A document (PDF, Word,
# plain text) is now inlined up to MAX_ATTACHMENT_CHARS with the environment on
# or off; MAX_TOTAL_ATTACHMENT_CHARS still bounds the message.
#
# With the code environment off there is nothing to read the rest from, so even
# data is inlined whole, exactly as before.
MAX_INLINE_ATTACHMENT_CHARS = 20_000
ATTACHMENT_PREVIEW_CHARS = 2_000

# --- Images ---
# An attached image is decoded, shrunk to fit inside this many pixels on its
# longer edge, and re-encoded before anything else sees it (chat_kit/images.py).
#
# 1568 is the edge Anthropic downsamples to before a model looks at an image, so
# sending more costs upload, storage and latency and buys nothing; OpenAI's own
# ceiling is similar. The re-encode is also what makes the stored bytes *ours* -
# Pillow's output, not the user's file - which is what lets the image route serve
# them inline where every other user file is a forced download (research/0025).
MAX_IMAGE_EDGE = 1568
# JPEG quality for photographs. Screenshots and anything with transparency stay
# PNG, because JPEG artefacts on rendered text are exactly what a model reading a
# screenshot of code does not need.
IMAGE_JPEG_QUALITY = 85

# --- Tools ---
# How many web_search calls one turn may make.
#
# The cap exists because of how a failed search was observed to play out: the
# model compensated by hammering search with near-identical queries, which both
# burned the turn's tool budget and tripped the provider's rate limiter for the
# next real query - a self-inflicted DoS. A miss must become a differently
# phrased query, and beyond this many searches the model should be consolidating
# what it has rather than re-querying. See research/0028.
#
# 20 since 2026-12-01 (shared-tools 0022 D3): at 10, multi-provider financial and
# legal research ran out before it found official sources (chat suggestion
# 64397749, three people). Brave prices a search at well under a cent.
MAX_SEARCHES_PER_TURN = 20

# How many photos one turn may read, because the shared reader bounds a single call
# but not how many calls are made. At its US$0.0026 worst case, this is about five
# cents a turn; a typical page costs a quarter of that (research/0065).
MAX_PHOTO_READS_PER_TURN = 20

# PDF reading stays inside a streaming tool call. Only inference is concurrent;
# PDFium rendering must stay on the calling thread (research/0068).
#
# The page cache is the app's, not the model's: it is one file per page, hidden
# from the project page's tree, and never tidied because it can hold paid OCR
# (research/0070).
PDF_CACHE_FOLDER = "documents"
PDF_OCR_WORKERS = 4
MAX_PDF_DOCUMENT_PAGES = 1000
MAX_PDF_PAGES_PER_READ = 50
MAX_PDF_PAGE_CHARS = 100_000
MIN_PDF_TEXT_CHARS = 40
PDF_RENDER_EDGE = 1568

# How many times the model may call tools before it must answer.
#
# Deliberately high. The marginal iteration is cheap - the resent prefix is a
# cache read at ~0.1x, so the loop's cost grows far slower than its length
# (research/0019) - and every cap before this one (8, then 12) was hit by a real
# research question that then had to answer from what it had.
#
# At this height the iteration count is no longer the binding limit, and the
# three budgets below are what actually end a runaway turn. Raising this without
# them would trade "answered too early" for "never answered at all": a turn that
# runs past the Cloud Run timeout, or past the model's context window, loses
# everything except whatever was persisted on the way down. See research/0021.
MAX_TOOL_ITERATIONS = 200

# How long the loop may keep asking for tools, in seconds.
#
# This is the budget that matters at 200 iterations. Cloud Run's request timeout
# is 1800s; crossing it kills the connection mid-turn and the user gets a partial
# answer they still paid for.
#
# The number is 1800 minus a reserve for the final answer, and the reserve is
# measured rather than guessed. On 2026-08-07 the same question on
# DeepSeek-V4-Flash-0731 generated 60.6 tokens/s streaming but only 11.4 on a
# slow call - a 5x spread, on provider load we do not control. A final answer of
# ~10,000 tokens (what that model actually used on a hard question) is ~165s at
# the fast rate and ~880s at the slow one. So the reserve has to cover the slow
# case: 600s, leaving 1200s of tool calling, which is still twenty minutes.
TOOL_LOOP_TIME_BUDGET_SECONDS = 1_200

# How much tool output one turn may hold in the model's context, in characters.
#
# fetch_url returns up to 50,000 characters, so 200 unbounded iterations is
# ~10M characters - roughly 2.5M tokens, past the window of every registered
# model. Beyond this budget the *oldest* tool results in the turn are trimmed to
# their preview, which costs a cache invalidation but keeps the turn alive; the
# alternative is a provider 400 partway through a long answer.
#
# 400,000 characters is ~100k tokens, which fits inside the smallest context
# window in the registry (262k, the two Qwen3.8 models) with room for the
# conversation itself. It is also part of the room a turn is assumed to need
# when deciding whether a conversation is too long to continue (research/0046).
TOOL_OUTPUT_CHAR_BUDGET = 400_000

# How much of a tool's output is kept for the user to expand in the UI. The full
# result goes to the model regardless - this caps only what is streamed to the
# browser and written to Firestore, because a fetch can return 50,000 characters
# and a turn can hold a dozen of them.
TOOL_RESULT_PREVIEW_CHARS = 2_000

# A past turn's tool work is replayed into the next one (research/0074, R2): the
# most recent answer's whole, every older answer's compacted - each result's
# preview cut to the first of these, and each string argument longer than the
# second (an old draft in a write_file, an old script) cut with a note. Measured
# on a week of document work in one project: 2.25M replayed characters became
# about 1M. An older draft is superseded by the file on disk, which the model
# can read; the last turn's draft and facts are what a follow-up needs whole.
REPLAY_OLDER_PREVIEW_CHARS = 500
REPLAY_OLDER_ARGUMENT_CHARS = 1_000

# --- Image generation ---
# The model behind the `images` skill's generate_image tool (research/0043, which
# replaced 0040's FLUX.2 [klein] on DeepInfra). OpenAI's Images API: one
# endpoint draws from a prompt, another edits - the same model given reference
# images - and every response carries its token usage, which is priced below
# and billed to the user like a model call. Measured live on 2026-09-23 with
# scripts/probe_image_generation.py.
#
# Flare rather than Sunburst: the same price grid, and Flare is OpenAI's default
# for speed; one Sunburst sample was no better and no faster. The dated snapshot
# is not pinned, the way the chat models are not.
IMAGE_MODEL = "gpt-image-2.5-flare"
IMAGE_GENERATION_URL = "https://api.openai.com/v1/images/generations"
IMAGE_EDIT_URL = "https://api.openai.com/v1/images/edits"
# Medium, measured at 1.3 cents a square picture: what FLUX cost, so no user's
# bill changes shape. `low` (the provider's own default, 0.6 cents) already
# looked good in the probe; `high` is 5.3 cents, 4x medium.
IMAGE_QUALITY = "medium"
# JPEG, because it is what the picture is kept as. A PNG comes back at ~1.2 MB,
# and `images.prepare` keeps a PNG a PNG (for screenshots and transparency), so
# asking for PNG would store and serve ten times the bytes for no visible gain.
# Unlike the DeepInfra endpoint, this one honours the field.
IMAGE_OUTPUT_FORMAT = "jpeg"
# Per million tokens, from developers.openai.com/api/docs/pricing on 2026-09-23.
# Text in is the prompt, image in is each reference, image out is the picture.
# No text output is priced for this model and none was ever returned.
IMAGE_PRICES_PER_MTOK = {"text_input": 5.00, "image_input": 8.00, "image_output": 30.00}
# 22-39s a call at every quality and size measured, against FLUX's 3.5s. The
# slowest single call was 39s; a retry doubles that, and a timeout is a wasted,
# unbilled call rather than a hang.
IMAGE_GENERATION_TIMEOUT_SECONDS = 180
# One retry on a 5xx. 4 of 21 probe calls answered 500 after 11-18s - including
# requests that succeeded unchanged on the next attempt - so a single failure is
# the provider's weather, not the request's fault.
IMAGE_GENERATION_ATTEMPTS = 2
# Both edges must be multiples of 16 or the call is a 400, so a requested size is
# rounded down before it is sent. The other limits (a minimum pixel budget
# somewhere between 768x768 and 1024x1024, aspect within 3:1, 3840 at most) are
# left to the provider, whose 400 names them in a sentence the model can act on.
IMAGE_EDGE_STEP = 16
# The largest edge the endpoint makes (3840x2160 worked). A picture is kept at
# the size it was made, so this is the ceiling `images.prepare` is given.
MAX_GENERATED_IMAGE_EDGE = 3840
# How many existing images one call may take as references. OpenAI documents 16;
# five were measured, each costing ~990 image tokens (0.8 cents).
MAX_REFERENCE_IMAGES = 16

# --- Queued messages ---
# A follow-up typed while a turn is still streaming is handed to the running
# generator rather than made to wait for it, so the model can act on it with its
# tools still out. See research/0029.

# How many un-delivered messages one conversation may hold. The queue is drained
# within seconds while a turn is live, so anything approaching this is either a
# runaway client or somebody typing into a stream that has already died - and the
# array lives on the conversation document, which Firestore caps at 1 MiB.
MAX_QUEUED_MESSAGES = 10

# How often the tool loop looks for a queued message, in seconds.
#
# Reading the queue is a round trip to Firestore in australia-southeast1, ~540 ms
# from us-central1 (research/0010), and the loop runs up to MAX_TOOL_ITERATIONS
# boundaries - polling every one of them could add nearly two minutes to a long
# turn. Throttling to this interval bounds the overhead to a few percent of wall
# clock while still picking a follow-up up within seconds of it being typed. The
# check made when the model stops talking is deliberately *not* throttled: that
# one is the last chance before the request ends.
QUEUE_POLL_INTERVAL_SECONDS = 5.0

# How often a streaming turn writes its answer so far to Firestore, for a
# browser that lost the stream and came back (data/live.py, research/0044). The
# same write is how a Stop reaches the generator, so this is also the longest a
# Stop waits while the model is talking. Each write is one ~85ms round trip,
# taken while the provider keeps generating into the socket - it delays drawing,
# not the answer.
LIVE_CHECKPOINT_INTERVAL_SECONDS = 2.0

# A live turn nobody has written to for this long is treated as dead: an
# instance that vanished mid-turn leaves its record behind and nothing would
# clear it. Longer than the quietest legitimate stretch - one sandbox command at
# its ceiling plus a cold start (SANDBOX_MAX_TIMEOUT_SECONDS +
# SANDBOX_BOOT_ALLOWANCE_SECONDS = 480s), during which there is nothing new to
# write.
LIVE_TURN_STALE_SECONDS = 600

# --- Code execution ---
# The sandbox service (services/sandbox). A separate Cloud Run service rather
# than a sidecar or an in-process sandbox: the point is that a model doing heavy
# work cannot disturb chat for anyone else, and that model-authored code runs
# somewhere holding no keys and no Firestore access. See research/0023.
#
# Empty means the feature is off - the tools are still registered so a
# conversation with the toggle on gets a clear "unavailable" rather than an
# unknown-tool error, which is the difference between the model explaining
# itself and the model looking broken.
SANDBOX_BASE_URL = os.environ.get("SANDBOX_BASE_URL", "")
WEB_TOOLS_BASE_URL = os.environ.get("WEB_TOOLS_BASE_URL") or SANDBOX_BASE_URL

# The NZ law service (shared-tools research/0008), which holds the New Zealand corpus
# for every app. Required by an app offering the `nz-law` family (`config.configure`).
NZ_LAW_URL = os.environ.get("NZ_LAW_URL", "")

# Where a workspace lives between turns, under `workspaces/{id}/` - a
# conversation's, or a project's (research/0052). The sandbox syncs it (with a
# token the app mints for that one prefix), the app stages uploads into it (0026)
# and serves downloads out of it (0025). **One bucket for every environment**
# since 0052, for the images bucket's reason below: the database is shared, so a
# project made on production must have its files when opened on testing. Each
# environment still has its own sandbox service; neither holds any role on this.
WORKSPACE_BUCKET = os.environ.get("WORKSPACE_BUCKET", "")

# The same ceiling the sandbox enforces (`services/sandbox/workspace.py`): its
# writable filesystem is memory-backed on Cloud Run, so this is a memory bound as
# much as a storage one. The app checks it before copying an upload in, which
# turns a later sandbox failure into a note on the file. Keep the two values in
# step.
MAX_WORKSPACE_BYTES = 500_000_000

# Projects need both: a project is a workspace, and a workspace needs the sandbox
# to work in it and the bucket to keep it (research/0052). Off without them,
# rather than offered and broken - the same rule as the code toggle.
PROJECTS_AVAILABLE = bool(SANDBOX_BASE_URL and WORKSPACE_BUCKET)

# Where kept pictures live, under `images/{id}/`: the ones a user attached, so
# later turns can be sent them again (0038), and the ones the image model made
# (0040). The app alone reads and writes it.
#
# One bucket for *every* environment, unlike the workspaces, because testing and
# production share one Firestore database (0036): a conversation started on
# chat-testing is opened on chat as often as not, and its messages name pictures
# by stored name alone. With a bucket per environment the picture stayed behind
# in the one it was made in and the other answered 404 - research/0044.
IMAGES_BUCKET = os.environ.get("IMAGES_BUCKET", "")

# Per command, not per turn. The turn has its own far larger budget
# (TOOL_LOOP_TIME_BUDGET_SECONDS), so a runaway loop costs one tool call.
SANDBOX_DEFAULT_TIMEOUT_SECONDS = 60
SANDBOX_MAX_TIMEOUT_SECONDS = 300

# Added to the read timeout on top of the command's own budget.
#
# The service scales to zero and its image carries polars, pyarrow and the
# document libraries, so the first call in a conversation waits for a real cold
# start - Cloud Run holds the request open while an instance boots, and from the
# client that is indistinguishable from a slow command. Generous on purpose: the
# alternative to waiting is failing a call the user is already watching.
SANDBOX_BOOT_ALLOWANCE_SECONDS = 180

# --- Static assets ---
# A year. Every static URL carries a content hash, so a changed file gets a new
# URL and the stale copy is never served - see static_assets.py.
STATIC_CACHE_SECONDS = 31_536_000

# --- Logging ---
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
