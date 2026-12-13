# Handover: the shared chat stack, what is still owed

**Temporary. Delete this file when everything below is done**, along with the private
appendix it points to, and say so in `research/0007`'s status line. Rewritten 2026-11-30 at
the end of the session that fixed the clinic app's bar. Earlier sessions' logs are in
git history; the records are in each repo's `research/`.

**This repository is public.** No people's names, client names, data, project numbers,
billing ids or keys here or in any commit. The clinic app is "the clinic app" and its
people are "its staff". The names and paths this file leaves out are in the **private
appendix**: `../lachlancahill-com-chat/HANDOVER-chat-kit.md`.

## Where things stand (2026-12-13)

Every app is on kit `3637811` (GPT-6.3 Astra replaces 6.2 Astra, llm-catalogue 0013),
deployed with traffic. Revisions are in llm-catalogue 0013's rollout table, and 0022's
for the pin before it. Chat's testing deployment still has
the old menus. The clinic app's traffic is pinned to a revision, so after its
`deploy/deploy.sh`, move traffic by hand (`update-traffic --to-revisions`).

Shared infrastructure: project `shared-services-lc` (us-central1) runs `nz-law` (chat
production, legal) and `nz-law-testing` (chat testing). `services/nz-law/README.md`.

Lachlan's direction (2026-11-29): centralise heavily. A part stays in an app only if a
*named, present* difference needs it. Prompts stay customisable by each app. Work fast.

The kit's records from the last three sessions: 0017 (one bar on every page), 0018 (an app's
own controls on a new chat; `starters` is gone), 0019 (a page drawing its own tabs; the theme
cookie is the theme showing). Every app serves the kit's bar at `4dfbfba` (0017-0019) since 2026-11-30, deployed with traffic: Lachlan develops on production for all of them now.

## Next: the feedback triage's remaining items (Lachlan, 2026-12-01)

The first cross-app triage (research/0022) closed or declined 13 rows and built the kit's
and moving-house's fixes. Everything below was agreed and left for later sessions. Row ids
are in each app's `suggestions` collection. Verdicts are typed beside Declined
(`/feedback/`), because a declined row without one tells the next model nothing.

**Chat**
- `30ea8aa0` (legislation.govt.nz blocks cloud servers; planned). 0022 D5 has the model
  tell the person to turn NZ law on. Check that happen live in a chat without the group.
  Then check whether the NZ law service holds the instruments the row names (the Criminal
  Procedure Rules 2012, the High Court Rules before 2016). Close it, or narrow it to what
  is missing.

**Legal**
- Build `bY2pMvE6` (4 raises): marking an answer pasted into an ordinary chat.
  `get_attempt` and `save_marking` refuse it as "not marking an attempt", so the mark is
  given but never saved to mastery.
- `GUDshFQL` (6, the top legal row): older Supreme Court of Canada readings have only
  internal passage numbers, so no pinpoint can be checked. Find a source with the reports'
  original page markers.
- Merge `WuDnwhT5` into `fHLX3aCt` and decline both: textbook chapters and articles the
  corpus cannot hold. Verdict: "Not held; upload the reading as a file."
- GPT-6.1 Sol is legal's default, and the kit's blurb for it is "The previous Sol". Give
  it words that do not read as outdated where it is the app's main model.

**Fitness**
- Fix `fX7brfg8`: logging a set while the rest timer is still green leaves the timer
  showing the rest as overdue (red).
- GPT-6.1 Terra (0022 D1) needs an OpenAI key in fitness's project, which it has never
  had. Lachlan's call.
- The `fitness-dev` database holds 2 stale rows. Ignore it or delete it.

**The clinic app** (the last triage was its 0203)
- `c7faf9c7` (planned): check that 0203's two-step deploy happened (its frames moved from
  `NEW_FRAME_NAMES` to `FRAME_NAMES`), then close it.
- `208ba4a8`: customer emails say "Anti-Wrinkle plan", not "injectable plan", for
  neuromodulator plans only. One line in the prompt or the email skill.
- The eleventh triage, in its own style: check each premise against the source system
  first, because "the data does not have X" has usually been about the views. Rows
  `851f0128`, `a8e292a3`, `290566e1`, `a128d815`, `4c5c36ed`, `efde0989`, `d5298ae2`.
  `d5298ae2` (a Word or PDF letter to attach) may be a kit feature rather than the app's.
- Set `AppConfig.icon` to its own tab icon (legal too): both still show chat's.
- 0021's part (`persistence` on its Dash inputs) is still owed.

**Moving-house**
- Nothing in code. The household's plan still holds the model's old "shift each Bookings
  row 14 days earlier" notes in the three permit details and in
  `item-check-earlier-gdt-booking-dates`. They are false (moving-house research/README,
  session 23) and are the household's to clear.

## Then: moving-house's feedback, two streams (Lachlan, 2026-12-01)

1. **Here first**: 0020 (one copy of each shared service; the globe's words) is built and
   rolled out (its record has the state). 0021 (every tab keeps its state) is built in the
   kit; each app's pin and deploy is at the record's foot. 0020 replaces section D's
   sandbox item.
2. **Then moving-house's own**: its research/0036 (the Plan page round four, the resupply
   facts).

## Before that (Lachlan, 2026-11-30)

1. **The clinic app**: done and serving (section A).
2. **Then the checks session**: Lachlan's signed-in checks on every production app
   (section B), each app's bar deployed with it, and section C's small items alongside.
3. Then section D's clean-up, and delete this file.

## A. The clinic app: done, serving

The bar, the pills and the bar's three fixes (its 0209–0211, the kit's 0019) serve on
`-00174-yuv` since 2026-11-30, the refresh jobs on the same image; the migration's rerun
found nothing. Switched without a click-through of the tag: Lachlan develops on production
now, to keep it simple and fast. His checks of it are in section B.

## B. Owed by Lachlan (needs his browser, phone or account): the checks session

No signed-in turn has run through IAP or a password login on any production app since its
move. Each was checked by its start-up log and, for fitness and moving-house, a real turn
run locally against production data. Each app's bar is deployed (table above); its check is on the live app.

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
- **The clinic app**: checked on a phone and taken as passed (Lachlan, 2026-11-30). Owed:
  delete the old `conversations`, `projects`, `uploads`, `suggestions` and `preferences` in
  its default database, the old uploads bucket's originals, and its
  `scripts/migrate_ask_to_chat_kit.py`.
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

- ~~The sandbox's code into one place, a shared one in `shared-services-lc`~~: now 0020 D2
  and D3.
- Superseded markers still to write: the clinic app's 0058 D5, 0060 §1.3 and its
  `run_python` line.
- Delete this file and the private appendix; update 0007's status.
