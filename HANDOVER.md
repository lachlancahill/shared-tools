# Handover: the shared chat stack, what is still owed

**Temporary. Delete this file when everything below is done**, along with the private
appendix it points to, and say so in `research/0007`'s status line. Rewritten 2026-11-29 at
the end of the session that moved fitness and moving-house onto the kit. Earlier sessions'
logs are in git history; the records are in each repo's `research/`.

**This repository is public.** No people's names, client names, data, project numbers,
billing ids or keys here or in any commit. The clinic app is "the clinic app" and its
people are "its staff". The names and paths this file leaves out are in the **private
appendix**: `../lachlancahill-com-chat/HANDOVER-chat-kit.md`.

## Where things stand (2026-11-29)

| App | On chat-kit | Serving | Record |
|---|---|---|---|
| chat | yes | production `-00079-8nd`, testing `-testing-00242-8g7` (shared-tools `1427360`) | chat 0079, 0080 |
| legal-assistant | yes | `legal-assistant-00028-vt8` (legal `290d899`, shared-tools `1cce2bf`) | legal 0045 |
| fitness | yes | `fitness-00020-gmg` (fitness `8cd2976`, shared-tools `eeafa09`); coach at `/coach`, 22 threads migrated | fitness 0016 |
| moving-house | yes | `moving-house-00044-b4m` (moving-house `b346102`, shared-tools `1d9be64`); chat at `/assistant/`, every chat shared, 12 conversations migrated | moving-house 0034 (0033) |
| the clinic app | yes | `caci-metrics-00168-p4r` (`f9af8be`, shared-tools `893caf6`); Ask at `/ask/`, its own sandbox (egress off), 186 conversations, 3 projects and 15 attachments migrated | its 0208; two gaps, see 3a |

Shared infrastructure: project `shared-services-lc` (us-central1) runs `nz-law` (chat
production, legal) and `nz-law-testing` (chat testing). `services/nz-law/README.md`.

Lachlan's direction (2026-11-29): centralise heavily. Challenge earlier "apps differ"
decisions: a part stays in an app only if a *named, present* difference needs it. Projects
become file-based everywhere, the clinic app's included. Prompts stay customisable by each
app. Work fast; a clinic issue will be fixed before its staff use it again.

## Next sessions (Lachlan, 2026-11-30)

1. ~~**The clinic app, in its own session** (section 3)~~: switched 2026-11-29; the migration
   rerun on 2026-11-30 found nothing left to copy.
2. **One nav for every app, the kit's**, one session (section 3a, A).
3. **The clinic app's data-driven pills**, one session (section 3a, B).
4. **Then a checks session**: Lachlan's signed-in checks on every production app
   (section 1), with section 2's small items alongside; fix what they turn up.
5. Then section 4's clean-up, and delete this file.

## 1. Owed by Lachlan (needs his browser, phone or account): the checks session

No signed-in turn has run through IAP or a password login on any production app since its
move; each was checked by its start-up log and, for fitness and moving-house, a real turn
run locally against production data.

- **chat production**: a new chat, a stored chat, a project, an upload, Stop, a queued
  follow-up, an NZ law project.
- **legal**: a subject link, a marking link from an attempt, an NZ comparison (the NZ pass
  runs only on Cloud Run).
- **fitness**: a coach turn and Debrief; a real iPhone home-screen check (dark only).
- **moving-house**: both people see the same chats; Sol on the plan; Stop; a queued
  follow-up; "Research this" on a budget line ends in a finding that links its chat.
- **the clinic app** (nobody has signed in since the switch): Ask from `/` for a person with
  it and the dashboards for one without; a stored conversation with a chart and an export
  (the link builds the file); a project's `PROJECT.md` read by a turn; an attachment's
  `upload_N` table; `run_python` on the sandbox (its first cold start); the mic; a starter
  loading a saved question; its staff's own device (`light-dark()` needs Safari 17.5).
  The old `conversations`, `projects`, `uploads` and `suggestions` in its default database,
  and the old uploads bucket's originals, stay until this passes; then delete them and its
  `scripts/migrate_ask_to_chat_kit.py`.
- **GitHub Support**: ask it to purge the cached old commits from the billing-id history
  rewrite (old `ab776fe`, `d6989fa`, `9b13d16` are still resolvable by SHA). Then re-verify
  from a fresh mirror, and delete `.git/chat-rollout-scrub-path` and the directory it names.

## 2. Small items still open (the checks session, alongside section 1)

- **Watch chat's memory** at 1 GiB until 2026-12-06
  (`run.googleapis.com/container/memory/utilizations`, chat 0080 has the query). If a day's
  p99 stays under ~300 MiB, try gen1 / 512 MiB (chat 0010), checking a PDF and a photo read.
- **legal's `OPENAI_KEY` secret** in its project: the service reads `OPENAI_API_KEY` now,
  but the `legal-probe-app` job still binds `OPENAI_KEY`. Move that job to
  `OPENAI_API_KEY`, then delete the secret. (moving-house's was deleted 2026-11-29.)
- The chat project's Compute Engine default account still has `editor` there: chat's own
  open item.

## 3a. The clinic app's two gaps (Lachlan, 2026-11-30)

Lachlan opened the switched app on 2026-11-30: its staff would find it confusing to navigate,
because two things built for it are missing. **Not reverting** (it is not used that day); both
are added instead, keeping the kit's look. Its staff should not be pointed at it until both
have shipped.

**A. One nav for every app, the kit's (one session, shared-tools).** Lachlan (2026-11-30): all
his apps may use the kit's nav if it is well designed; the aim is that moving between the chat
and an app's other pages feels like one app. Today each app has *two* navs that disagree: its
own hand-written bar on its pages (fitness's and legal's `base.html`, moving-house's pages, the
clinic's Dash header and workspace switcher) and `AppConfig.pages` in the kit's sidebar on the
chat page. Build in `packages/chat-kit`:
- **One definition.** `AppConfig.nav`: the app's tabs in order, the chat one of them; a
  callable of the user id where tabs follow grants (the clinic's). It **replaces `pages`**
  (0011 D3) and every app's own `<nav>`.
- **Rendered on the server, one function.** The person and the current path in, the bar's
  markup out, with the current tab marked. Jinja pages include it from their base template;
  Dash gets it by overriding `interpolate_index` (it runs per request, so per-person tabs
  work). No client fetch, no second implementation.
- **The same bar everywhere.** App name left, tabs, and on the right one menu for what every
  app has: settings, theme, feedback, admin (for admins), sign out. That menu takes in
  fitness's footer links and legal's Settings, Feedback, Admin and Corpus links. The kit's
  theme tokens on every page; its CSS namespaced so it cannot fight Dash's or an app's.
- **Two levels in the clinic app.** The kit bar is the top level (Ask and the workspaces, by
  grant); Dash keeps its page tabs and filter bar under it. Dash's own header and switcher go.
  Its refresh date needs a home: decide whether the bar gets a small slot for app text.
- **Phones decided with mocks, in the session**: a top bar that scrolls sideways, or a
  bottom tab bar (fitness and moving-house are used mostly on a phone, and the chat's
  composer is also at the bottom). Draw both at phone width, choose, record why.
- A record (shared-tools research, next number) with these decisions; tests in `tests/kit`
  and `tests/browser/kit`, a phone width included. Commit, push, then move every app onto it
  at its next pin, deleting its own nav: the clinic app first (it blocks its staff), then
  fitness, moving-house, legal and chat.

**B. The pills, the clinic app's own (one session, its repo; anything the kit lacks to host
them is a small kit hook built first).** Their purpose is a well-defined prompt for a
recurring activity, filled from real data: its 0110/0115/0150/0176. The move reduced them to
fixed starters (`"One-on-one pack for "`) and left the model to choose the person and the
period, which is what the dropdowns existed to prevent (a pack about the wrong person or
month). Bring back:
- Each template's controls with choices from the data: active staff; the finished periods of
  a grain (week, fortnight, month) by `is_past`, i.e. from `last_refreshed`, not the clock,
  defaulting to the last; the P&L's months; none for "Today's one thing", whose button is the
  ask. The old `webapp/chat/templates.py` (before its `7eba87f`) has it; port it, keep the
  bodies verbatim, and keep each template's skill loaded on the conversation.
- Drawn by the app's own page module (`webapp/ask_page/ask.js`) on a new chat, its choices
  from an app route, filling the question with its title (each pack named by its choices,
  its 0110). The kit's part, if needed, is only a place for an app's module to draw on the
  new-chat screen and a way to start a turn with a skill, words and a title: name it in a
  kit record as hosting an app's own controls, not as templates in the kit.
- Update its 0208 D6 (superseded in part) and its 0110's status.

Then redeploy the clinic app with no traffic on a tagged URL, click through it as its staff
would, switch traffic, and rerun its migration (it picks up what the old Ask gained; a
project changed in the old Ask after the first copy is *not* recopied: fix that first if one
has been).

## 3. The clinic app: done 2026-11-29 (its 0208), kept for the record until clean-up

Size (2026-11-29): `webapp/chat` is ~16,000 lines (its tools: SQL over the semantic layer,
charts, Excel exports, Word/PDF/email/workbook readers, projects; `views.py` alone ~3,000)
plus `webapp/assets/chat.js` (~2,500) and `voice.js` (~300). Plan it over sessions, kit
first, and deploy it only whole. A suggested order: (a) the sandbox service here with an
egress setting, deployed in its project; (b) dictation in the kit; (c) an app's own segment
types and marks on the server; (d) the app on the kit behind a route its staff do not use
yet, its data migrated on a copy; (e) the switch.

- ~~Ship its undeployed work first~~: done, `caci-metrics-00167-52s` serves `5d1512f`
  (its 0207's status). It works on branch `feature/web-app`.
- ~~`init_app(server, config)`~~: built (shared-tools 0015); moving-house uses it. Ask
  becomes the kit's page at its route (`chat_path`); the Dash pages stay. Keep Dash's
  `assets/` out of the kit's `/static/`.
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
- **Models are a privacy surface** (its 0060, narrowed by its 0207 on 2026-11-29): the
  zero-retention gateways plus OpenAI's models on 30-day retention with training off; Sol
  stays the default. It never offers `nz-law`, and nothing of it goes in
  `shared-services-lc`.
- Its `tests/ui` drive the old page: move those guarding behaviour the kit now owns into
  `tests/browser/kit`, delete the rest. Check on its staff's own devices (`light-dark()`
  needs Safari 17.5).

### The recipe (as fitness and moving-house followed it)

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

## 4. Clean-up, once the clinic app has moved

- **The sandbox's code** from the chat repo's `services/sandbox` into `services/sandbox`
  here, with a deploy script taking a project and an egress setting. The clinic app needs
  its own (egress off); Lachlan's personal apps could share one in `shared-services-lc`
  (0007 D7, "possible later"; moving-house would then drop its own search and fetch).
- Superseded markers still to write: the clinic app's 0058 D5 / 0060 §1.3 / its
  `run_python` line. (Done 2026-11-29: moving-house 0027, fitness 0001 D7 and 0015, legal
  0043, llm-catalogue 0001, the clinic's 0060 retention line.)
- ~~Delete `packages/chat-ui`~~: deleted 2026-11-29.
- Delete this file and the private appendix; update 0007's status.
