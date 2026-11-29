# Handover: the shared chat stack, what is still owed

**Temporary. Delete this file when everything below is done**, along with the private
appendix it points to, and say so in `research/0007`'s status line. Rewritten 2026-11-30 at
the end of the session that brought back the clinic app's pills. Earlier sessions' logs are in
git history; the records are in each repo's `research/`.

**This repository is public.** No people's names, client names, data, project numbers,
billing ids or keys here or in any commit. The clinic app is "the clinic app" and its
people are "its staff". The names and paths this file leaves out are in the **private
appendix**: `../lachlancahill-com-chat/HANDOVER-chat-kit.md`.

## Where things stand (2026-11-30)

| App | Serving | Built, not deployed | Record |
|---|---|---|---|
| chat | production `-00079-8nd`, testing `-testing-00242-8g7` | the kit's bar, `4096b16` on `testing` | chat 0079, 0080 |
| legal-assistant | `legal-assistant-00028-vt8` | the kit's bar, legal `663bcd7` | legal 0045, 0046 |
| fitness | `fitness-00020-gmg` | the kit's bar, fitness `75f5035` | fitness 0016, 0017 |
| moving-house | `moving-house-00044-b4m` | the kit's bar, moving-house `0adf7e1` | moving-house 0034, 0035 |
| the clinic app | `caci-metrics-00168-p4r` (`f9af8be`) | the bar and the pills, `701b9dd` (chat-kit `4413f0c`), on revision `-00173-lij` at the `pills` tag with **no traffic** | its 0208, 0209, 0210 |

Shared infrastructure: project `shared-services-lc` (us-central1) runs `nz-law` (chat
production, legal) and `nz-law-testing` (chat testing). `services/nz-law/README.md`.

Lachlan's direction (2026-11-29): centralise heavily. A part stays in an app only if a
*named, present* difference needs it. Prompts stay customisable by each app. Work fast.

The kit's records from the last two sessions: 0017 (one bar on every page), 0018 (an app's
own controls on a new chat; `starters` is gone).

## Next sessions (Lachlan, 2026-11-30)

1. **The clinic app's dashboards with the kit's bar, fixed, then deployed** (section A). One
   session, the clinic repo and the kit as needed.
2. **Then the checks session**: Lachlan's signed-in checks on every production app
   (section B), each app's bar deployed with it, and section C's small items alongside.
3. Then section D's clean-up, and delete this file.

## A. The clinic app: three faults in the bar's first build, then the deploy

Lachlan clicked through the `pills` tag on 2026-11-30. The pills are right. Three faults
are in 0209 (the workspaces as tabs in the kit's bar), not in the pills. **Do not switch
traffic until all three are fixed**, and its staff should not be pointed at the app before then.

1. **Filters no longer carry from one workspace to another.** Before 0209 the workspaces were
   panels of one Dash page, so the filter store (`FILTER_STORE`, a `dcc.Store` in
   `webapp/layout.py`, memory storage) outlived a switch. 0209 D2 made each workspace a path,
   `/dashboards/<workspace>/`, and a switch a page load, which drops the store. **Filters
   applied on one tab must still apply on the next.** That is important to the clinic app, not
   a nicety. Also check whether a filter should survive a trip to Ask and back. If so, the
   store needs `storage_type="session"` (or `"local"`), whatever else changes.
2. **A switch reloads the page.** Lachlan would rather it did not. The likely shape is: on a
   Dash page, the bar's workspace tabs change the `dcc.Location` (`refresh=False`) instead of
   loading, and `show_active_workspace` shows the panel, as the old switcher did. The links
   stay real links: a new tab, a bookmark and Ask's tab still load. That needs a small kit
   hook in `nav.js`: a page can claim the bar's links for paths it draws itself, and the bar
   moves its current-tab mark. Name it in a kit record (0017 D2 superseded in part) as an app
   handling its own paths, not as Dash support. Keep 0209 D2's guarantees: an address names a
   workspace, and an ungranted one resolves to one held. The callback refusal (`access.register`)
   stays the boundary. Make sure a switch made without a load is still checked against the
   grants.
3. **Light and dark do not sync between the kit's pages and Dash.** The kit keeps the choice in
   `localStorage` (`nav.js`, key `theme`), writes a `theme` cookie only when a choice is made,
   and with no choice follows the system. Dash reads only the cookie (`nav.chosen_theme`,
   `webapp/theme.py`) and draws "System" as light (0209 D4). Suspects, not yet confirmed:
   a choice made before 0017 is in `localStorage` with no cookie behind it; "System" on a
   dark OS is dark on Ask and light on the dashboards; the Dash page's `data-theme` stamp
   disagrees with what `nav.js` applies. Reproduce each one in the kit's browser tests. The
   fix is one source of truth both sides read. For example, `nav.js` writes the cookie from
   `localStorage` on every page, and "System" is resolved the same way on both: the
   dashboards follow `prefers-color-scheme`, with figures redrawn as on a choice, or the
   kit's page also draws "System" as light. Keep a choice redrawing the figures without a
   reload if item 2 makes that easy.

Each fix gets a browser test where the behaviour is the kit's (`tests/browser/kit`), and the
clinic app's `tests/ui` or `tests/test_access.py` where it is the app's. Update 0209 (D2, D4),
and 0017 if the kit changes.

**Then deploy**, as on 2026-11-30: `deploy/deploy.sh` has no no-traffic mode. The last
session ran a copy of it with `--no-traffic --tag=<name>` on the service deploy and stopped
before the job moves. Then:

1. Lachlan opens the tag through IAP (nothing else can: the proxy is refused) and clicks
   through as its staff would: the filters across tabs, the theme both ways, each pill, Ask
   from `/` and the dashboards for a person without it.
2. `gcloud run services update-traffic caci-metrics --to-tags=<tag>=100` (region
   `australia-southeast1`, project in the clinic repo's `deploy/deploy.sh`).
3. Move both refresh jobs to the same image tag (`deploy.sh`'s last step: the jobs run the
   image they were last pointed at).
4. Rerun the migration (`scripts/migrate_ask_to_chat_kit.py`, dry run first). Its 2026-11-30
   dry run found nothing, and the old Ask has not served since 2026-11-29.
5. Update 0209 and 0210's status lines with the revision.

## B. Owed by Lachlan (needs his browser, phone or account): the checks session

No signed-in turn has run through IAP or a password login on any production app since its
move. Each was checked by its start-up log and, for fitness and moving-house, a real turn
run locally against production data. Deploy each app's bar (table above) as part of its
check.

- **chat production**: a new chat, a stored chat, a project, an upload, Stop, a queued
  follow-up, an NZ law project.
- **legal**: a subject link, a marking link from an attempt, an NZ comparison (the NZ pass
  runs only on Cloud Run).
- **fitness**: a coach turn and Debrief; a real iPhone home-screen check (dark only).
- **moving-house**: both people see the same chats; Sol on the plan; Stop; a queued
  follow-up; "Research this" on a budget line ends in a finding that links its chat.
- **The bar on every app** (0017): on each, the tabs between the chat and the app's pages,
  the menu (Settings, theme, Admin, the app's links), and on a real phone the tabs scrolling
  with the current one in view. Fitness: no bar on a session in progress. Legal: Feedback
  opens the note on a tutor page and lands on the backlog from the chat.
- **The clinic app**, after section A: a stored conversation with a chart and an export (the
  link builds the file); a project's `PROJECT.md` read by a turn; an attachment's `upload_N`
  table; `run_python` on the sandbox (its first cold start); the mic; a pill's pack, named by
  its choices; its staff's own device (`light-dark()` needs Safari 17.5). The old
  `conversations`, `projects`, `uploads`, `suggestions` and `preferences` in its default
  database, and the old uploads bucket's originals, stay until this passes. Then delete them
  and its `scripts/migrate_ask_to_chat_kit.py`.
- **GitHub Support**: ask it to purge the cached old commits from the billing-id history
  rewrite (old `ab776fe`, `d6989fa`, `9b13d16` are still resolvable by SHA). Then re-verify
  from a fresh mirror, and delete `.git/chat-rollout-scrub-path` and the directory it names.

## C. Small items (alongside section B)

- **Watch chat's memory** at 1 GiB until 2026-12-06
  (`run.googleapis.com/container/memory/utilizations`, chat 0080 has the query). If a day's
  p99 stays under ~300 MiB, try gen1 / 512 MiB (chat 0010), checking a PDF and a photo read.
- **legal's `OPENAI_KEY` secret** in its project: the service reads `OPENAI_API_KEY`, but the
  `legal-probe-app` job still binds `OPENAI_KEY`. Move that job to `OPENAI_API_KEY`, then
  delete the secret.
- The chat project's Compute Engine default account still has `editor` there: chat's own
  open item.
- The kit's namer reads only the question (0018). The clinic app's "Today's one thing" was
  named from its answer before the move (its 0155), so its sidebar row was the action. It is
  named for the morning now (its 0210 D3). Naming from the answer is a kit change, if wanted.

## D. Clean-up

- **The sandbox's code** from the chat repo's `services/sandbox` into `services/sandbox`
  here, with a deploy script taking a project and an egress setting. The clinic app has its
  own (egress off). Lachlan's personal apps could share one in `shared-services-lc` (0007 D7,
  "possible later"; moving-house would then drop its own search and fetch).
- Superseded markers still to write: the clinic app's 0058 D5, 0060 §1.3 and its
  `run_python` line.
- Delete this file and the private appendix; update 0007's status.
