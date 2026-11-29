# Handover: all outstanding work on the shared chat stack

**Temporary. Delete this file when everything below is done**, along with the private
appendix it points to, and say so in `research/0007`'s status line. Written 2026-11-29 at
the end of the session that built the NZ law service (`research/0008`) and moved legal and
chat testing onto it; extended the same day by the rollout session that promoted chat to
production and scrubbed the billing id. It replaces the per-app plan that lived in the chat
repo.

**This repository is public.** No people's names, client names, data, project numbers,
billing ids or keys here or in any commit. The clinic app is "the clinic app" and its
people are "its staff". The names and paths this file leaves out are in the **private
appendix**: `../lachlancahill-com-chat/HANDOVER-chat-kit.md`.

## Session log — 2026-11-29, rollout decisions (read this first)

Lachlan's answers in the rollout session. **These settle the open questions below; where
they conflict with an earlier note, these win.** The four other apps are still to move: see
"State when this session ended".

| Question | Decision |
|---|---|
| Chat production | **Promote without waiting for signed-in testing.** Lachlan has not tried testing and accepts the risk. `scripts/deploy.sh production` ran at the end of the session: production is now on the kit (see "State when this session ended"). The `testing` → `main` PR is open. |
| The clinic app | **ChatGPT models are allowed**, on 30-day retention with training opted out in Lachlan's account settings. This settles the conflict between "zero-retention gateways only" and its own `0207` (Sol via the ChatGPT plan is the staff default): keep its `0207` choice. Record this in the clinic app's research, marking the zero-retention-only line as narrowed rather than silently ignored. |
| Pace | Work fast; any clinic issue will be fixed before its staff use it again. Do not hold the clinic's migration for the policy question. |
| moving-house | **Every chat stays visible to both users**, as today, not only chats in a shared project. Design that in the kit (D1's "real difference"). Cost ledger: keep historical and non-chat calls; count new kit chat usage once, including the plan-paid share (`plan_cost`). *This ledger part was recommended, not explicitly confirmed — confirm before building it.* |
| legal-assistant | **Work from `main`.** `main` was fast-forwarded to the deployed `chat-ui` branch and pushed; the nine-commit lag is gone. No separate merge decision remains. |
| Timing | "Now is good." There is no quiet window to wait for; deploy moving-house and the clinic app when their code is ready, with PITR on for the production-only ones. |
| Devices | The clinic staff's own-device check happens after its migration, not before. Fitness still needs a real iPhone home-screen check. |
| Git history | **Scrub the billing account id from history before anything else.** Done — see below. |

### History rewrite (done)

`main` was rewritten with `git filter-repo` (literal redaction of the account id in
`services/config.sh`, which had held it from `9b13d16` until `d6989fa` replaced it with a
lookup). The rewritten branch was force-pushed and verified from a fresh mirror: all 671
reachable objects, no match. The three other branches (`chat-ui`, `chatgpt-plan`,
`checker-answer-names`) never contained the file and were not rewritten.

| Old | New |
|---|---|
| `ab776fe` (previous `main` tip) | **`1427360`** |
| `d6989fa` | `b70740a` |
| `9b13d16` | `aa49c74` |

**The old commits are still fetchable by SHA from GitHub** (it keeps unreachable objects).
Removing them needs a GitHub Support request to purge the cached views; do that, then
re-verify with the same fresh-mirror check. Do not assume the force-push alone was enough.

Pins updated to `1427360` and pushed:

- chat `testing` `ce226c8` — chat-kit, chatgpt-plan, nz-law, photo-ocr; `uv lock` changed
  no library version; 3 tests, ruff clean.
- legal `main` `6407ad2` — chat-ui, chatgpt-plan, legal-core, legal-corpus, nz-law;
  208 tests, ruff clean. **Not deployed yet.**

### Constraints on the next session

**Lachlan's ChatGPT plan limit is reached** (noted at the end of this session): for the next
two and a half hours, do not run checks that depend on the plan. That covers any OpenAI
model turn (the kit asks the plan first and only falls back to the API key on a refusal),
`scripts/probe_chatgpt_plan.py`, and legal's plan probes. The API-key fallback is expected
to work, but do not rely on the plan paying, and do not read a plan-shaped result from a
test run now. Prefer non-OpenAI models (DeepSeek V4.1 Flash on DeepInfra) for smoke turns,
or wait.

### State when this session ended

- **Chat production is deployed and serving the kit.** `scripts/deploy.sh production`
  built and applied the shape (`NZ_LAW_URL`, 1 GiB) and routed traffic to
  `lachlancahill-com-chat-00079-8nd`. Its log says "Application ready: 16 models across 4
  providers (anthropic, deepinfra, openai, together)" with no warning or error; `/` answers
  302 to `/login`, `/login` 200. `main` is still behind: **PR #55 (`testing` → `main`) is
  open and not merged.** Merge it once CI is green. No signed-in turn has run on production.
- **Legal is not deployed.** `main` is current and pins the clean history; the next step is
  `deploy/deploy_app.sh` (production only).
- **Fitness, moving-house and the clinic app are untouched.**
- **shared-tools has uncommitted, incomplete work**: the start of the kit's `iap` sign-in
  (`config.py`, `app.py`, `constants.py`, `data/users.py`, `routes/auth.py`,
  `routes/chat.py`, `templates/index.html`, `templates/settings.html`). The design is in
  "Kit: `iap` sign-in" below. It has **not** been run or tested; finish or discard it
  deliberately, do not assume it works. `constants.invitation_secret()` is now called only
  for password apps, so an IAP app does not need the signup secret.
- A temporary rewrite workspace path is recorded in `.git/chat-rollout-scrub-path`; delete
  it (and the directory it names) once the GitHub purge is requested.

### Order for the next session

1. Merge PR #55 (`testing` → `main` in the chat repo) once CI is green; production already
   runs the code, so this only moves `main`. Then a signed-in check on production when the
   plan limit has passed (a new chat, a stored chat, a project, an upload, Stop, a queued
   follow-up, an NZ law project).
2. Remove the corpus grants chat no longer needs (section 1, item 2).
3. Finish or discard the kit's `iap` work; add its tests (`tests/kit`) and browser coverage,
   then commit and push. Every consumer pin moves only after that.
4. legal: deploy `main`, one real tutor turn, then start its move onto the kit.
5. fitness → moving-house → the clinic app, per "The recipe for one app".
6. **Write the records this session's decisions still lack**: chat 0079/0080 rollout (the
   production revision and PR), the clinic app's research (ChatGPT allowed on 30-day
   retention, training off; the zero-retention-only line narrowed), moving-house's research
   (every chat shared; the ledger rule), and `research/0007`'s status line. `HANDOVER.md` is
   the to-do list, not the record.

## Read first

1. `research/README.md`, then `research/0007-chat-kit.md` (the plan, the order, "As built")
   and `research/0008-nz-law-service.md` (the NZ service, "As built"). They are the record;
   this file is the to-do list.
2. `packages/chat-kit/README.md`: what an app supplies, and the environment table.
3. The chat app's `CLAUDE.md` ("The one architectural idea", "Gotchas") and its
   `research/0079` (the first migration) and `0080` (NZ law from the service).
4. Each app's own `research/README.md` before touching it.

Lachlan's direction (2026-11-29): centralise heavily. All five apps are chat apps, so
sending, stopping, queueing, uploads and projects are universal. Challenge earlier "apps
differ" decisions rather than defer to them: a part stays in an app only if a *named,
present* difference needs it. Projects become file-based everywhere, the clinic app's
included, and the models must keep them tidy. Prompts stay customisable by each app.

## Where things stand

| App | On chat-kit | NZ law | Deploys from |
|---|---|---|---|
| chat | **production and testing** (production `-00079-8nd`, testing `-testing-00242-8g7`; chat `testing` `ce226c8`, shared-tools `1427360`; PR #55 to `main` open) | production and testing: the service | `testing` branch → testing; `main` → production (image only, by trigger). Production's shape was applied by `deploy.sh production` |
| legal-assistant | no | the service (`-00026-sh7`, legal `aa1b1ab`) | `main`, production only, `deploy/deploy_app.sh` (`main` now equals `chat-ui`; pins `1427360` in `6407ad2`, not yet deployed) |
| fitness | no | – | – |
| moving-house | no | – | prod only |
| the clinic app | no | – (never: its data stays in its project) | – |

Shared infrastructure: project `shared-services-lc` (us-central1, NZ$20 budget) runs
`nz-law` (chat production, legal) and `nz-law-testing` (chat testing), both from
`7cdd60c36c3f`, API version 1. `services/nz-law/README.md` has how to deploy and smoke-test.

## 1. Finish what is in flight

1. **Chat production onto the kit** (chat 0079, 0080). **Done 2026-11-29**:
   `scripts/deploy.sh production` applied the shape (`NZ_LAW_URL`, 1 GiB) and routed
   traffic to `-00079-8nd`; it started cleanly. **Open: PR #55 (`testing` → `main`)** — merge
   it once CI is green. Then the signed-in check, when the plan limit has passed: a new chat,
   a stored chat, a project, an upload, Stop, a queued follow-up, an NZ law project.
2. **Then remove the corpus grants chat no longer needs**: `objectViewer` on the NZ corpus
   bucket for chat's runtime account and for its project's Compute Engine default account
   (left from before chat 0076). Check nothing else in that project runs as the default
   account first (chat's research README has an open item on that account's `editor` role).
3. **Watch** chat's memory at 1 GiB for a week (`run.googleapis.com/container/memory/utilizations`;
   chat 0080 has the query's shape). If a day's p99 stays under ~300 MiB, try gen1 / 512 MiB
   for the faster cold start (chat 0010), checking a PDF read and a photo read on it.
4. **Legal's branches**: **done 2026-11-29** — `main` was fast-forwarded to the deployed
   `chat-ui` branch and pushed. Legal now works from `main`; its pins are `1427360`
   (`6407ad2`). Deploy it next.
5. **The billing account id in history**: **done 2026-11-29** — `main` rewritten, the old
   commits mapped in "History rewrite" above, and chat and legal re-pinned. **Still to do:**
   ask GitHub Support to purge the cached old commits (they are still resolvable by SHA).

## 2. Migrate the other four apps (0007's Order)

0007 counts five chat apps; chat is on the kit, so four remain. If Lachlan means a sixth
(he said "5/6"), ask which before planning it; `personal-agent` is the only other app-like
project and is not in 0007.

### The recipe for one app

1. **Kit first.** Build what the app needs that the kit lacks (listed below) in
   `packages/chat-kit`, with tests in `tests/kit` (and `tests/browser/kit` for the page),
   then commit and push. Each is a feature every app gets: name the real difference before
   adding any setting.
2. **App on the kit.** Python 3.13; Flask; `chat-kit` and every other shared-tools package
   it uses pinned at one commit (copy chat's `scripts/check_legal_release.py`, its test and
   its Dockerfile line). Environment defaults and an `AppConfig` as chat's
   `src/chat_app/__init__.py`, then `create_app(CONFIG)`; the app's other pages register on
   the same Flask app. An app offering `nz-law` sets `NZ_LAW_URL`, and its runtime account
   needs `run.invoker` on the service: add it to `CALLERS` in `services/nz-law/deploy.sh`.
3. **Its tools.** Its domain tools and skills, through the kit's registration (step 2 below
   builds it). The `about` layer says what the app is for; each tool gets display phrases.
4. **Its data.** A one-off script moving its conversations into the kit's schema
   (`chat_kit/data/conversations.py`: a conversation document, a `messages` subcollection,
   assistant turns as ordered `segments` plus flat `content`). Dry-run on a copy, back up,
   run. Keep the script in the app's `scripts/` until the old data is deleted.
5. **Delete the old chat code**: routes, store, client, loop, templates, scripts. Record
   what was tried and why it lost in the app's research; mark superseded records.
6. **Check**: the app's tests, the kit's suite at the pinned commit, a real turn on its
   testing deployment (or a quiet day, for prod-only apps), and a phone.

### 2.1 legal-assistant (the closest)

- Already Flask, Python 3.13, chat-ui, a copy of chat's routes (`/api/chat`, `/live`, `/stop`,
  conversations) and `data/live.py`. Its `turn.py` and `llm.py` retire.
- Kit feature it needs: **a chat started with a skill loaded** (its subject picker loads a
  subject's framework). Fitness's Debrief needs the same: build it once, as a composer
  control or a starting request that pre-loads named skills.
- Its own: the tutor tools and skills, drills, exams, binder, report and feedback pages,
  the Canadian corpus (in process; 0008 D1), and `nz_canon` (an app tool calling the NZ
  service). Its seven NZ tools now differ from the kit's `nz-law` group only in their
  descriptions: use the kit's group and drop its copies unless a description difference
  matters to the tutor (check its research 0024).
- Its NZ check merges with Canada's (`legal_app/checks.py`); the kit's check is NZ only.
  The kit needs the Canadian pass as an app hook, or legal keeps its own check route.
- Sign-in is IAP: needs 2.2's `iap` mode. Read its research 0014, 0042, 0043 and 0044 first.

### 2.2 Kit: `iap` sign-in and an app's own tools (0007 step 3)

- `iap`: the user from `X-Goog-Authenticated-User-Email`, a user document made on first
  sight, no login pages. Legal, fitness, moving-house and the clinic app all sit behind IAP.
- An app's tools and skills registered through `AppConfig` (or a call beside it). One
  `ToolSpec` gives the server's schema and the page's display phrases, replacing each app's
  hand-kept JavaScript `TOOLS` table.

**The start that exists (uncommitted, untested — 2026-11-29).** The design, so it is not
redesigned from scratch:

- `AppConfig.iap_allows: Callable[[str], bool] | None`. `None` keeps today's password mode.
  A callable switches the kit to IAP **and** keeps the app's own access policy: legal passes
  its allow-list, the clinic app its staff-access record. IAP is the service's only invoker;
  the header is the identity, and the callable is the second door, as legal's `ALLOWED_EMAILS`
  is today.
- In IAP mode `create_app` installs a Flask-Login `request_loader` that reads the header,
  requires the `accounts.google.com:` issuer, lowercases the address, refuses anything with
  a `/`, and provisions the user on first sight (`User.from_iap`, a `create` so two cold
  instances racing cannot duplicate). **A browser cookie is never accepted in IAP mode.**
- The password blueprints (`auth_bp`: login, signup, password change, logout) are not
  registered in IAP mode; `/api/csrf` moves out of `auth.py` to a kit route that both modes
  get. Log out and the password card are hidden by `app_config.iap_allows` in the templates.
- `ACCOUNT_CREATION_SECRET` is no longer read at import: `constants.invitation_secret()` is
  called only by the signup route, so an IAP deployment does not need the secret.
- **Still to do**: run it at all; tests for the loader (issuer, missing header, disallowed
  user, provisioning race), the routes that are absent, and the cookie refusal; a browser
  test; then each app's `iap_allows` and deploy shape (`--iap`, no login page). Delete this
  block when the work is committed or discarded.

### 2.3 fitness

- **FastAPI to Flask** (44 routes, ~1,500 lines in `src/fitness/web`; Lachlan agreed).
  Python 3.12 to 3.13 (its Dockerfile is `uv:python3.12-bookworm-slim`).
- The coach's tools (`coach/tools.py`, ~1,200 lines) and skills (debrief and the rest)
  become app tools; its skills-that-carry-tools are already the kit's mechanism.
- Its Settings page's model choice goes: the composer's picker replaces it (DeepSeek V4.1
  Flash on DeepInfra and Together; its 0010, 0012, 0013).
- `add_to_profile` maps onto the kit's "About you"; its feedback and `log_feedback` onto the
  suggestions loop (decide the data move with Lachlan).
- Debrief (`POST /coach/debrief/{session}`) becomes a chat with the debrief skill loaded.
- Dark only: set the `--cu-*` and core tokens. Check a real iPhone as a home-screen app.
- Its conversations are in the OpenAI chat-completions shape: migrate them.

### 2.4 moving-house (prod only, two users)

- The HTMX chat page, the 3 s poll and the progress document go (its 0027, 0010);
  streaming, Stop and the queue replace them.
- **Its conversations are shared by both users** ("either of you can pick any conversation
  up"); the kit's belong to one user. A real difference to design in the kit:
  conversations visible to every user of an app, or a shared project both belong to. Ask.
- Tools: `record_finding` (drafts on a budget line), `bank_transactions`, and its own
  `web_search`/`fetch_url`. The kit's `fetch_url` and `browse` run on a sandbox service:
  give it one (see 3) or keep its fetch as an app tool.
- "Research this" on a budget line becomes a chat started with the line's context.
- Its cost ledger (`llm_calls` with `plan_usd`) against the kit's `usage`: decide which the
  Overview page reads.
- Check its `/agent` API (its 0029) writes through stores the move does not touch. Drafts
  and the Telegram reminders are not chat.
- Request timeout to the kit's 1800 s (it has 600 s). No testing environment: deploy on a
  quiet day with PITR on (its 0020).

### 2.5 the clinic app (the largest; its staff use it daily)

- **Ship its undeployed work first** (its 0199–0207, "built, not deployed").
- Dash owns the Flask server, so the kit needs to **install onto an existing Flask app**
  (`init_app(server, config)` beside `create_app`). Ask becomes the kit's page at its
  route; the Dash pages stay. Keep Dash's `assets/` out of it.
- Retire its chat package (agent, client, store, routes, uploads, attachments, titles,
  usage, suggestions), its 2,500-line chat script, its voice script and the chat CSS.
  **Dictation becomes a kit feature** (its voice script and transcribe route): every app
  gets the mic.
- Its own: the semantic-layer tools and skills (its 0159–0163), charts (`[chart:N]`),
  exports (`[export:N]`), `draft_email` (0193). These need **an app's own segment types and
  marks** in the kit: the transcript takes `segments` hooks (0006 D5); the server needs the
  same.
- Saved questions (its 0110) map onto the kit's saved prompts plus new-chat starters; its
  admin pages (chats, usage, access, per-user model, 0149) onto the kit's admin console.
- **Projects to files** (0007 D7): each project (its 0130 plans, 0132 proposals, 0142
  check-ins) into a workspace whose `PROJECT.md` holds name, goal, status, how it works and
  history; milestone queries become files; proposals become the model suggesting a project.
- **Its own sandbox deployment, egress off** (0007 D7), in its own project: libraries baked
  in, no `fetch_url`/`browse`. This reverses its 0060 "no `run_python`"; write why there.
- **Models are a privacy surface** (its 0060): only zero-retention gateways in `model_ids`.
  It never offers `nz-law`, and nothing of it goes in `shared-services-lc`.
- Its `tests/ui` drive the old page: move those guarding behaviour the kit now owns into
  `tests/browser/kit`, delete the rest. Check on its staff's own devices (`light-dark()`
  needs Safari 17.5).

## 3. Clean-up, once the apps have moved

- **The sandbox's code** from the chat repo's `services/sandbox` into
  `services/sandbox` here, with a deploy script taking a project and an egress setting.
  Lachlan's personal apps could share one deployment in `shared-services-lc` (0007 D7, "possible
  later"; moving-house is the first to want one). The clinic app keeps its own.
- Delete `packages/chat-ui` once legal and fitness are off it, and its README line.
- Superseded markers: moving-house 0027, fitness 0001 D7 and 0015, the clinic app's
  0058 D5 / 0060 §1.3 / its `run_python` line, legal 0043; and a line in llm-catalogue 0001
  that its "revisit if the same client bug is fixed twice" condition was met (0007 D6).
- Delete this file and the private appendix; update 0007's status.
