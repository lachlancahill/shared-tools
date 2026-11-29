# 0007 — chat-kit: one chat stack for every app

- Date: 2026-11-29
- Status: accepted. Chat, legal, fitness and moving-house are on it (2026-11-29; see "As
  built" and each app's record); the clinic app follows (`HANDOVER.md` at this repo's
  root, deleted when it moves).
- Supersedes: 0006 D1 ("composer, sending, sidebar ❌"). chat-ui is absorbed (D3).
- Challenges, and overturns where the table says so: chat 0077 D1/D2, llm-catalogue 0001
  ("not a shared client"), moving-house 0027, fitness 0001 D7, the clinic app 0058 D5 / 0060 §1.3 and
  0060's "`run_python` is not needed".

## Context

Five apps are chat apps: chat (chat.lachlancahill.com), legal-assistant, fitness's coach,
moving-house's assistant and the clinic app's Ask page. Each built the same
things separately. chat 0077's "what copying has cost" table measured the transcript half of
it. The server half is the same story, read off the code on 2026-11-29:

| Solved | In | And again in |
|---|---|---|
| A turn outlives its connection; a live snapshot a second browser follows | chat 0044 (`data/live.py`) | legal (`data/live.py`, copied); the clinic app 0140/0145, written separately |
| Stop that stops the model, not just the drawing | chat 0044 | the clinic app 0135 (`GeneratorExit`) |
| A follow-up queued while a turn runs | chat 0029 | the clinic app 0135 |
| The whole thread, refused at the start when it will not fit | chat 0046, 0056 | the clinic app 0158, 0204 |
| Conversation document plus a messages subcollection | chat | legal; the clinic app 0171 |
| Skills that carry tools behind a constant tool array | the clinic app 0162 | chat 0039; fitness 0003 |
| Attachments: PDFs, Word, workbooks, images, emails | chat 0066/0068/0069 | the clinic app 0189/0199 |
| Feedback that a coding session triages | chat 0041/0055 (suggestions) | the clinic app 0192; moving-house 0007; fitness 0005; legal (backlog) |
| One "Enter sends" rule | – | written in four apps |

chat-ui (0006) shared the transcript and stopped there, because "the apps differ for real
reasons" in sending, the composer and the sidebar. Lachlan asked for the opposite default
(2026-11-29): they are all chat UIs, most of it should be shared, and new apps should be
light. He accepts large changes to every repo for it.

**The test this record applies:** a part stays in an app only if a *named, present*
difference needs it. "Apps differ" is not enough.

## Decisions

### D1 — What is shared: everything a chat app does, except what is about its domain

| Part | Before | Now | The difference that would keep it in the app |
|---|---|---|---|
| Transcript (markdown, work lines, marks, following) | chat-ui | ✅ kit | – |
| Composer, the new-chat screen, sending, stopping, queueing, editing, recovering | per app | ✅ kit | None found: the four copies differ only in what sits in the bar |
| Sidebar, search palette, menus, theme, toasts | chat | ✅ kit | moving-house 0027 rejected a sidebar for two people. A drawer that starts closed costs them nothing |
| Uploads (direct to GCS) and reading attachments | per app | ✅ kit | – |
| Conversations, live turns, queue, usage, titles, saved prompts, profile | per app | ✅ kit | – |
| The tool loop, provider clients, reasoning replay, budgets, costs | per app | ✅ kit | Was llm-catalogue 0001's reason. See D6 |
| Skills mechanism, tool groups, web tools, code tools, PDFs, images, dashboards | chat | ✅ kit | – |
| Projects (files, notes, tidy-up) and the code execution client | chat | ✅ kit | See D7 |
| Sign-in, the admin console, the suggestions loop | chat | ✅ kit | IAP apps sign in differently: an identity mode (D5) |
| **The app's tools and skills about its own data** | app | **app** | Fitness's sessions, the clinic app's views, moving-house's budget |
| **What the app is about (`about`), which models it offers, names and words on the page** | app | **app** | Each app's domain and its privacy rules (the clinic app: zero-retention gateways only). How each model is shown is the kit's; the preamble is the kit's by default, built for the tools the app offers, and the app's to replace (D10) |
| **Pages that are not the chat** (fitness's logger, the clinic app's dashboards) | app | **app** | Not chat |

### D2 — What the kit is

| Option | Fixes reach every app | A new app is small | One version of front and back | Chosen |
|---|---|---|---|---|
| Several packages (ui, server, agent) | ✅ | ⚠️ | ❌ two pins can disagree on the event names | ❌ |
| **One package, `chat-kit`: a Flask app factory plus its templates and static files** | ✅ on a bump | ✅ config, tools, prompt | ✅ | ✅ |
| Apps become tool groups inside chat | ✅ | ✅ | ✅ | ❌ The chats sit beside their apps' own pages ("Debrief" on a session, "Research this" on a budget line), behind their own IAP; the clinic app's clinic data may not live in chat's project |
| A runtime bundle | ✅ too well | ✅ | ✅ | ❌ 0001 decision 6 still holds: a bad release would reach every app past its tests |

An app is now: environment variables, an `AppConfig` (name, words on the page, an `about`
layer, which models it offers), its own tools and skills, and any pages that are not the chat. `chat_kit.create_app`
returns the Flask app.

### D3 — Where it lives, and chat-ui

`shared-tools/packages/chat-kit`, pinned by commit like every other package. chat-ui's static
files move into it (served at `/chat-ui/` as before, so templates and module imports keep
their paths). **The chat-ui package is frozen**: legal and fitness keep their pinned commits
until they move. A transcript fix goes into chat-kit only, and chat-ui is deleted when its
last consumer has moved.

Python **3.13** for the kit and every consumer: chat, legal and moving-house already run it;
fitness and the clinic app move up as part of their migration.

### D4 — How a turn runs, everywhere

chat's model, unchanged: the model call runs inside the request and streams as named SSE
events. A live snapshot (`live_turns/{id}`) is written every 2 s and before each tool call;
deleting it is Stop. A follow-up is queued on the conversation document and the turn splits
around it. The whole thread is sent and refused at the start if it will not fit.

| App's current model | Becomes |
|---|---|
| fitness: store the message, then a second request streams; `claim_reply`; "busy" reloads | the kit's single request and live snapshot. `claim_reply` is what the live record already does |
| moving-house: the turn inside a request, the page polling a progress document every 3 s | streaming; the poll and the progress document go |
| the clinic app: its own stream, republish (0145), queue (0135) | the kit's. 0145's republish is the live snapshot |
| legal: a copy of chat's | the kit's |

### D5 — Who the user is

| Mode | Used by | How |
|---|---|---|
| `password` | chat | Flask-Login, invitation code, throttled attempts (chat 0045) |
| `iap` | legal?, fitness, moving-house, the clinic app | `X-Goog-Authenticated-User-Email`. A user document is made on first sight |

Two real modes, one setting. `iap` is built when its first consumer moves, not before. *Built 2026-11-29 as `AppConfig.iap_allows`: [0009](0009-iap-sign-in.md).*

### D6 — The tool loop is shared

llm-catalogue 0001 rejected a shared client because the clients were "where the apps differ
for real reasons: the native Anthropic SDK and the SSE `Turn` here, the Responses API in
legal, two gateways and preserved thinking in the clinic app", and said to revisit "if the same client
bug gets fixed twice". Both conditions have changed:

- Every app now calls OpenAI's models on the Responses API through `chatgpt-plan`. The
  usage-limit-before-the-first-words bug was fixed once (0005) *because* that part was shared.
- The live snapshot, the context refusal and skills-with-tools were each solved two or three
  times (the table above).
- The differences are a provider adapter (Anthropic, chat completions, Responses), and chat
  already has all three, measured against llm-catalogue.

The kit's loop is chat's `Turn`: 200 iterations, bounded by time, tool output and spend, ended
by appending a user turn rather than withdrawing tools (chat 0021); reasoning carried between
calls (chat 0057); costs from catalogue prices and the plan's figure.

### D7 — Projects are files, everywhere, and kept tidy

Lachlan (2026-11-29): make every app's projects file-based, because models do better with more
freedom. the clinic app's projects become files too, each with a README explaining it. The point to keep
across all of them is that the model keeps the project tidy.

| Question | Choice | Why |
|---|---|---|
| What a project is | chat 0052's: a workspace `project-{id}` of files shared by its chats, plus the agent-kept `PROJECT.md` snapshotted into each new chat's prompt | Already built, tested and on production |
| the clinic app's projects (0130: a plan is four kinds of document, milestones store queries; 0132 proposals) | Migrated once into workspaces: `PROJECT.md` holds the name, goal, status, how the project works and its check-in history; milestones' queries become files the model can rerun | One kind of project. The model reads and edits files rather than four document types |
| Tidiness | chat 0070 everywhere: `documents/` hidden, no empty files, workspace rules in the project layer, the deterministic Tidy up button, and `PROJECT.md` kept current by the model. The agent tidy (0070's unbuilt item 4) is built in the kit when the next app moves | The rule Lachlan named. A rule in the kit's project layer reaches every app |
| The code execution service | **Shared code, deployed per GCP project.** It moves from `chat/services/sandbox` to `shared-tools/services/sandbox` | One implementation and its tenancy rules (0052: a token per workspace, model code as its own user, a wipe between workspaces) |
| One deployment for all apps | ❌ for the clinic app; possible later for Lachlan's personal apps | Clinic data stays in the clinic app's project. That deployment has **egress off** (libraries baked in, no `fetch_url` or `browse` on it), because model code holding customer data next to the open internet is an exfiltration path. That was 0060's worry about `run_python`, and a separate zero-privilege service with no egress answers it |

### D8 — Configuration

Environment variables for what differs by deployment: project, database, buckets, sandbox URL,
secrets from Secret Manager in the app's own project. They are read by `chat_kit.constants`
exactly as chat's constants were. An `AppConfig` passed to `create_app` holds what differs by
app. Behaviour limits (attachment caps, tool budgets, page sizes) are the kit's constants, the
same for every app. An app needing a different limit is a reason to change the kit's, not to
add a setting.

### D9 — How a shared change reaches the apps

Unchanged from 0001/0006: each app pins a shared-tools commit and bumps it deliberately, with
its own tests. Added: the kit's own suite (the chat app's ~690 tests, moved with the code)
and its browser tests run in shared-tools before a commit is pinned anywhere. A shared CSS or
behaviour change can still break an app that did nothing, at its next bump: that is what its
tests and testing deployment are for.

### D10 — Which tools an app offers, and what the model is told (2026-11-29, after the build)

Lachlan, after the first build: the system prompt should not be fixed by the kit unless it
follows which out-of-the-box tools are on, and an app must always be able to change it. Some
apps will not want web tools. NZ law should be off by default.

| Question | Option | Chosen | Why |
|---|---|---|---|
| Who owns the preamble | The kit, fixed | ❌ | An app without the web would still be told how `fetch_url` fails |
| | Each app writes its own | ❌ as the default | Every app would rewrite the same guidance on answering, drafting and the tool budget, and drift |
| | **The kit's, built from sections for the families the app offers; the app may replace it whole** (`AppConfig.preamble`) or add to it (`about`) | ✅ | The common case is free, and nothing is locked. The sections (`DATE`, `ANSWERING`, `WORKING`, `WEB_TOOLS`, `TOOL_BUDGET`) are importable, so an app can keep some and rewrite others |
| How an app turns tools off | Per tool | ❌ | A tool's text lives in three places (the list sent, its skill, the prompt); turning off one of them is how a model is told about a tool it does not have |
| | **Per family** (`AppConfig.tools`: `web`, `images`, `dashboards`, `feedback`, `nz-law`, `photo-ocr`) | ✅ | A family that is off is absent from the list sent, the skills index, the preamble and the code manual, and a call naming its tool is refused |
| What is on by default | Everything | ❌ | NZ law loads a gigabyte of corpus when used (D11), and few apps need it or photo reading |
| | **`web`, `images`, `dashboards`, `feedback`; the two groups off** | ✅ | The two groups also stay opt-in per project for an app that offers them |

Uploads, projects, the code environment (on when a sandbox is configured) and the skill tools
are not families: every app has them. The chat app offers every family, so its tool lists and
its prompt are byte-identical to before (checked against the previous text).

### D11 — NZ law as its own service (built 2026-11-29 in [0008](0008-nz-law-service.md), not with the legal app's move, and in its own project)

| Option | App memory | First NZ call | Image | Cost of running | Leaning |
|---|---|---|---|---|---|
| In each app's process (today) | +600 MiB to 1.2 GiB; chat had to move to 2 GiB gen2 for every turn (chat 0062, 0063) | 10-18 s inside the request, on every cold app instance | DuckDB, LanceDB, PyArrow, NumPy in every app | none extra; a corpus read grant per app | ❌ |
| **One service holding the corpus; the kit's NZ tools and citation check become thin clients** (as `fetch_url` and `browse` already are, on the sandbox) | apps back to small instances | 10-18 s only when the service itself is cold | the legal libraries leave the kit | one more scale-to-zero service; an invoker grant per app | ✅ |
| A package extra, still in-process | as today | as today | only where installed | none | ⚠️ the step before the service, if it comes first |

~~The service belongs with the corpus: the legal app owns its ingest and already has
`services/`. So it is built when the legal app moves onto the kit (Order step 2).~~
Superseded by 0008 D2: built in shared-tools, deployed to `shared-services-lc`, and
legal moved onto it ahead of its move to the kit. It needs:
a small HTTP API for the six tools and the citation check, ID-token auth like `sandbox.py`'s,
and a version in its API so a kit and a service from different commits refuse each other
loudly. Photo reading stays in-process: a small classifier and a remote model call, no corpus.

## How it works

```mermaid
flowchart TB
  subgraph app["an app: about 100 lines plus its tools"]
    env["environment: project, database, buckets, secrets"]
    cfg["AppConfig: name, words, preamble, models"]
    own["its tools, skills and other pages"]
  end
  subgraph kit["chat-kit"]
    page["templates and static: shell, composer, transcript, turn controller"]
    routes["routes: /api/chat, live, stop, queue, conversations, uploads, projects, admin"]
    turn["Turn: the tool loop, providers, skills, budgets, costs"]
    data["Firestore: conversations, live_turns, users, usage, prompts, projects"]
  end
  sandbox["code execution service (shared code, per-project deployment)"]
  app --> kit
  routes --> turn --> data
  turn --> sandbox
```

A turn: the composer posts `/api/chat`; the route resolves the user, the conversation, the
model and the attachments, and hands a `Turn` to the SSE response. The turn streams events
(`delta`, `thinking`, `tool`, `tool_result`, `queued`, `done`…), checkpoints the live record,
runs tools through the registry, and persists the answer as ordered segments. The page's turn
controller draws them through the transcript and recovers from the live record if the
connection drops.

## Order

| # | Work | Gate |
|---|---|---|
| 1 | chat-kit from chat's code; chat becomes config on it (done 2026-11-29, "As built") | The suite in shared-tools, chat's own tests, testing deployment |
| 2 | legal: the closest (same routes, a copy of `live.py`). Its tutor tools and subject picker are its own | Its tests; its browser tests |
| 3 | `iap` identity mode; the tool and skill registration an app with its own domain tools needs | Built with fitness, its first consumer |
| 4 | fitness: FastAPI to Flask, Python 3.13, the store migrated, the coach on the kit; Debrief becomes "a chat with a skill loaded" | Its tests; a real iPhone |
| 5 | moving-house: the store migrated, HTMX chat page removed, "Research this" a chat started with the line's context, timeout raised, Kevin's `/agent` checked | Prod-only, so a quiet day with PITR on |
| 6 | the clinic app: Ask on the kit, mounted on Dash's Flask server; projects to files (D7); sandbox deployment without egress; its staff's history migrated | `tests/ui`; its staff's devices; the undeployed 0199–0207 work shipped first |
| 2b | NZ law as a service (D11): **done 2026-11-29, ahead of step 2 (0008)** | Legal's and chat's NZ turns on testing; app memory back down |
| 7 | The sandbox's code into `shared-tools/services/sandbox`; chat-ui deleted | Every app off chat-ui |

## Consequences

- A new chat app is environment, an `AppConfig`, its tools and a deploy script.
- The kit is large: the chat app's code moved here. A change to it is a change to five apps,
  which is the point; its tests are the guard.
- chat-ui is frozen until its two consumers move, so a transcript fix made in the meantime
  reaches chat only.
- Each app's existing conversations need a one-off migration into the kit's store (chat's
  already are in it).
- Revisit D2 if an app's chat needs a behaviour the kit cannot express without a mode nobody
  else uses. Each such mode is the "real difference" this record asks to be named.

## As built, 2026-11-29 (chat)

| Plan | Built | Why |
|---|---|---|
| The app supplies its preamble | **The kit keeps the preamble; the app adds an optional `about` layer** after it. *Revised the same day by D10: the kit's preamble follows the families the app offers, and an app may replace it* | Chat's preamble turned out to be all about the kit's features - web tools and how they fail, the tool budget, "About you", working on a user's material. Each app writing its own would lose that. Chat's `about` is empty, so its prompt is byte-identical and no cached prefix moved |
| The app supplies its model menu | **The kit holds every model and how it is shown** (name, menu levels, blank position, ceiling); the app names which ids it offers, in order, its default and its title model | How a model is driven is a measured fact (llm-catalogue) plus one judgement that is the same in every app. Retired-id successors are the kit's too |
| Hooks for an app's own tools and skills | **Not built yet**. *Built since: 0010* | Chat has none of its own; they are built with fitness, the first app that has (Order step 3) |
| `iap` sign-in | Not built. *Built since: 0009* | Same: built with its first consumer |
| NZ law and photo OCR as an app's groups | **In the kit**, with legal-core, legal-corpus and photo-ocr as its dependencies. *Off by default since D10; NZ law to become a service (D11)* | Two apps use NZ law. Imported lazily, so they cost an app image size, not start time. Revisit if an image gets slow to build |

**What moved:** all of `chat_app` (~14,800 lines of Python), the templates, `static/` (~5,900
lines of JavaScript, CSS, fonts, the sprite, Plotly), chat-ui's modules into `ui/`, the icon,
font and vendor build scripts, and the tests: 696 in `tests/kit` (chat's own, renamed) and 45
browser tests in `tests/browser/kit`, all passing in Chromium, WebKit and Firefox beside
chat-ui's 24.

**What chat kept:** `src/chat_app/__init__.py` (environment defaults and its `AppConfig`,
~60 lines), `main.py`, deploy scripts and service shapes, the sandbox service, its research,
and three tests (the config builds, its default prompt, the release check). Its record is
chat research/0079.

**Things to know when working in the kit:**

- `chat_kit.constants` reads the environment at import, and `GOOGLE_CLOUD_PROJECT` has no
  default. An app sets its environment before importing the kit: chat does it by importing
  `chat_app` first. Both are first-party in ruff's isort, so the order survives `--fix`.
  A script that imports `chat_app` only for this needs `# noqa: F401`, or ruff deletes it.
- `config.configure` runs in `create_app` and fills `llm.models.AVAILABLE_MODELS` and
  `MODELS_BY_ID` in place, so existing `from … import` of them see the app's models.
- The tests' `TEST_CONFIG` (`tests/kit/conftest.py`) offers every model the kit knows, so a
  model's menu is tested once, here.
- shared-tools' `tests/` is a package now (`tests/__init__.py`), so the kit's tests import
  each other as `tests.kit.…`; the legal tests import `tests.conftest`.
- All of the kit's packages are pinned at one commit (`chat/scripts/check_legal_release.py`
  now includes chat-kit).
