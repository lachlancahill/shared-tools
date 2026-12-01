# chat-kit

A whole chat app as one Flask factory: the page (shell, composer, transcript, turn
controller), the turn loop and its providers, conversations, live turns, queueing,
uploads, projects, sign-in and the admin console. Every chat app is built on it
([research/0007](../../research/0007-chat-kit.md)).

## An app on the kit

An app that already owns a Flask server can call `chat_kit.app.init_app(server, config)`.
Reserve `/static/` for the kit (`Flask(..., static_folder=None)`); serve host assets at
another path. Host forms and machine APIs keep their own authentication and request checks.

```python
import os

os.environ.setdefault("GOOGLE_CLOUD_PROJECT", "my-project")  # read at import: set first

from chat_kit import config
from chat_kit.app import create_app
from chat_kit.config import AppConfig

app = create_app(
    AppConfig(
        name="Coach",
        hello="What are we training?",
        about="",  # a layer of the system prompt about this app
        default_system_prompt="You are a direct, knowledgeable coach.",
        model_ids=("openai/gpt-6.2-sol", "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1017"),
        default_model_id="openai/gpt-6.2-sol",
        title_model_id="openai/gpt-5.6-luna",
        tools=(config.IMAGES, config.FEEDBACK),  # no web tools, no NZ law
    )
)
```

**Tools and the prompt** (research/0007 D10). `tools` lists the kit's tool families the app
offers: `web`, `images`, `dashboards` and `feedback` by default; `nz-law` and `photo-ocr` only
when listed. A family that is off is absent from the tools sent, the skills index and the
prompt. The preamble is the kit's, built for those families (`prompt.preamble`), unless the app
passes its own as `preamble=` (with `{today}` for the date); `prompt.DATE`, `ANSWERING`,
`WORKING`, `WEB_TOOLS` and `TOOL_BUDGET` are there to build one from. `about` adds a layer after
it, for what the app is for.

**The app's own tools and skills** (shared-tools 0010). `app_tools=` takes the kit's
`ToolSpec`s and `app_skills=` its `Skill`s; they are registered after the kit's. A tool
runs with the kit's `ToolContext` as its last argument, and its `display=Display(...)` is
how the page names it. A tool naming a skill is carried by it. A page starts a chat for a
purpose by linking to `/?skill=<name>&q=<words>`: the skill is loaded before the first
answer, and the words wait in the composer.

**An app with its own corpus and pages** (shared-tools 0011). `check_answers=` checks every
answer with the app's own corpus in place of the kit's NZ-only check; `always_on=` names
groups every conversation has without a project. A family the app does not offer leaves its
tool names free for the app's own.

**One bar on every page** (shared-tools 0017). `nav=` is the app's tabs in order, the chat one
of them: `(Tab("Today", "/"), Tab("Coach", "/coach"))`, or a callable of the viewer's id
when tabs follow grants. `menu=` adds the app's own links (`MenuLink`) to the bar's menu,
beside Settings, the theme, Admin and Log out. The kit's pages draw it themselves; an app's
Jinja base template puts `{{ kit_nav_head() }}` in its `<head>` and `{{ kit_nav() }}` at the
top of its `<body>`, and a Dash app calls `chat_kit.nav.head()` and `chat_kit.nav.bar(path,
note=...)` from `interpolate_index`. `nav.chosen_theme()` is the theme a server-drawn page
should draw in; the page hears `kit-theme` on the document when it changes.

`chat_path=` puts the chat page somewhere other than `/` when the app's own home is there
(shared-tools 0012); the kit's other routes (`/api/`, `/settings`, `/admin/`) stay at the root.

`status=` adds what the app's data says now at the foot of the prompt, once per turn;
`theme="dark"` fixes the theme (shared-tools 0013). `icon="/app-path/favicon.svg"` is the
app's tab icon on the kit's pages (shared-tools 0022 D2); the kit's chat icon otherwise.

**Cards, people and an app's own controls** (shared-tools 0016, 0018). `page_folder=` and
`page_module=` give the chat page an ES module of the app's own, whose `segments` draw the
app's segment types, and whose `newChat(host, { ask })` draws the app's controls on a new
chat, `ask({ question, skills, title })` starting it;
a tool appends one to `context.shared`, numbered with `context.place("chart")`, and the
answer places it by writing `[chart:1]`. `skill_allowed=(user_id, skill)` hides a skill from
anyone it is not for;
`code_always=True` gives every conversation the code environment, and so a workspace. Dictation
is on whenever `DEEPINFRA_API_KEY` is set.

`shared_chats=True` shares all conversations and project files among the people the app
admits through IAP (0014). Profiles, saved prompts and usage still belong to each person.

**Sign-in** (shared-tools 0009). Passwords by default: the kit's login, signup and invitation
code. An app behind IAP passes `iap_allows=`, a callable taking the lowercased address and
saying whether it may come in (its allow-list or staff record): the user is IAP's
`X-Goog-Authenticated-User-Email`, made on first sight, and the password pages are gone.
Deploy it with IAP as the only invoker.

**The environment** is what differs by deployment, read by `chat_kit.constants` at
import:

| Variable | Default | What |
|---|---|---|
| `GOOGLE_CLOUD_PROJECT` | required | Firestore, buckets, and where local runs read secrets |
| `FIRESTORE_DATABASE` | `(default)` | |
| `ADMIN_USERNAME` | none | The one account that sees the admin console |
| `WORKSPACE_BUCKET`, `SANDBOX_BASE_URL` | unset | Both set: projects and the code environment |
| `IMAGES_BUCKET` | unset | Attached and generated pictures |
| `FLASK_SECRET_KEY` | required | From the environment, or Secret Manager locally |
| `ACCOUNT_CREATION_SECRET` | required by a password app | The signup code; an IAP app never reads it |
| `LOCAL_IAP_EMAIL` | unset | An IAP app run locally: who is signed in. Ignored on Cloud Run |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPINFRA_API_KEY`, `TOGETHER_API_KEY`, `BRAVE_API_KEY` | optional | A provider with no key has its models hidden |
| `WEB_TOOLS_BASE_URL` | optional | Cloud Run URL for `fetch_url` and `browse`; defaults to `SANDBOX_BASE_URL`. It does not enable code or projects. |

The ChatGPT plan connection is shared by every app (`constants.PLAN_*`, shared-tools 0005).

## Deploying an app on it

Before an app's first deploy on the kit, create the composite indexes its queries need in
the app's database: `packages/chat-kit/scripts/deploy_indexes.sh <project> <database>`.

## Reading the code

The code came from the chat app (`lachlancahill-com-chat`) on 2026-11-29 with its
history of decisions. **A bare `research/NNNN` in a comment here is the chat app's
record**; shared-tools' own are cited as "shared-tools NNNN". The chat app's `CLAUDE.md`
holds the rules that cost a bug (the live turn, Stop, the queue, the whole thread, skills
that carry tools, the static files' hashes, the workspace and image safety rules) and
applies to this code unchanged.

- `ui/` is the transcript's modules (once the `chat-ui` package, deleted 2026-11-29), served
  at `/chat-ui/`.
- `scripts/build_icons.py`, `build_fonts.py` and `build_ui_vendor.sh` rebuild the sprite,
  the fonts and the vendored markdown, highlighting and maths libraries.

## Develop

From the shared-tools root:

```bash
uv run pytest tests/kit                         # ~700 tests, no network
uv run --group browser pytest tests/browser     # the page in a real browser; BROWSER=webkit, firefox
```
