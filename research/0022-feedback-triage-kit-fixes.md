# 0022 — The first cross-app feedback triage: what the kit fixed

- Date: 2026-12-01
- Status: accepted, built and deployed on 2026-12-01 (rollout below)

## Context

Lachlan asked for a triage of every app's `suggestions` backlog (shared-tools 0020 D4
put them all on the kit's store, one per app database). 143 rows, 40 open or planned:
chat 17, the clinic app 9, legal 5, moving-house 4, fitness 2 (and 2 in `fitness-dev`).
He agreed the recommendations on 2026-12-01 and asked for the kit's and moving-house's
fixes in the same session. The rest are in HANDOVER.md.

Closed or declined in the stores the same day, with a verdict on each:

| App | Row | Now | Why |
|---|---|---|---|
| chat | `8424d010` images "silently" missing (16 raises) | done | chat 0059: the model claimed pictures it never made; the history now carries each picture's record |
| chat | `cc7d0803` no stream after a reconnect | done | chat 0044, now the kit's live turns |
| chat | `f4381567` no pandas | done | the tools service installs packages |
| chat | `0f535f84` search returns nothing | done | the old self-hosted search, replaced |
| chat | `502de790` long PDFs cut at 100k | done | `read_pdf` reads by page range |
| chat | `c987b703` + 5 merged: sites that block cloud servers | declined | no residential proxies; say so and use another source |
| chat | `07b661b6` live data in dashboards, `519097ab` dashboards with code off | declined | no network in dashboards by design; turn code on |
| legal | `37iaxZiX` `Interpretation Act, s 8.1` | done | legal's debug note 2026-10-16 |
| fitness | `In8K0Own` silent switch mutes the timer | done | `navigator.audioSession.type = "playback"` since 2026-09-30 |

## Decisions

### D1 — GPT-6.1 Terra beside Sol, and what each is called

Lachlan: Terra in every app; Sol presented as the smart option, Terra as reasonably smart
and cheaper. Terra is exactly half Sol's price ($1/$5 against $2/$10).

| Model | Blurb before | Blurb now | Featured |
|---|---|---|---|
| GPT-6.2 Sol | Everyday work at a lower price | Smart: the right pick for most work | ✅ |
| GPT-6.1 Terra | Lighter work, quick answers | Capable, at half Sol's price | ✅ (was ❌) |

Each app adds `openai/gpt-6.1-terra` to its `model_ids`. Fitness has no OpenAI key, so it is
left out until Lachlan decides on one (HANDOVER).

### D2 — An app's own tab icon

Moving-house's assistant tab showed chat's icon (`f27967ec`): `_ui.html` always linked
`chat_icon.png`. `AppConfig.icon` is the address of the app's icon; empty keeps the kit's.
An address rather than an endpoint, because `AppConfig` is built before there is an app
to resolve one.

### D3 — Twenty searches a turn

| Option | Diligence turns finish | Guards the rate-limit spiral (0028) | Chosen | Why / why not |
|---|---|---|---|---|
| Keep 10 | ❌ three people hit it (`64397749`) | ✅ | ❌ | Long financial and legal research ran out before the official sources |
| 20 | ✅ | ✅ still a cap | ✅ | Brave is well under a cent a search |
| No cap | ✅ | ❌ | ❌ | The cap exists for a failed search hammered again |

2026-12-22: The web preamble distinguishes this cap from the general tool budget.
Results count down even on a miss. With five searches left, the model gets a
reminder to prioritise primary sources while it can still find them. The last
result already explains how to keep reading pages and flag unverified claims,
without needing a rejected call.

### D4 — A step shows what was asked, then what came back

Moving-house's `b9388079`: an expanded step showed only the result, so a feedback note or a
plan edit read as its receipt. The arguments were already in every stored and live tool
segment. An expanded step now has **Request** (each argument as `name: value`, a
multi-line value below its name) above **Result**. Drawn with `textContent` like the
result, so nothing model-written is markup.

Not built from the row: a per-tool formatter and redaction. No tool's arguments hold
anything the person should not see (credentials travel in headers, never arguments), so
there is no field to redact; add both when one exists.

### D5 — A tool group that is off, named so the person can turn it on

*For NZ law, measured on 2026-12-20: the line alone was never passed on. The web tools now
say it themselves (debug/2026-12-20-held-rules-read-as-not-held.md).*

Chat's `30ea8aa0`: legislation.govt.nz blocks cloud servers, and a chat without NZ law
hunted it anyway. Lachlan: it should still be allowed, but should prompt the user to turn
the tool on — or perhaps simply be always on.

| Option | Unrelated chats unchanged (chat 0062) | Cost per answer | Chosen | Why / why not |
|---|---|---|---|---|
| NZ law on in every chat (`always_on`) | ❌ the skill in every index | ❌ every answer sent to the NZ checker | ❌ | A service call on every answer in every chat, for a few legal questions |
| Name the groups that are offered but off, at the foot of the skills index | ✅ two lines, no prose | ✅ none | ✅ | The model tells the person to turn it on in the project's settings |

The note lists each group by its project-page label and description (`tool_groups.DETAILS`).
A group the app has always on (`always_on`) is never off. A group limited to named accounts
(`TOOL_GROUP_USERS`) is left out, because the index does not know who is asking. The row stays planned until it is seen working.

### D6 — The tools service re-reads the bucket on every call

Chat's `325ed302`: a file `write_file` wrote was there on one call, gone on the next, back
on the one after. The service runs up to three instances at `containerConcurrency: 1`, and
a warm instance re-read GCS only when the call carried `refresh`, which the kit sent on
the turn's first code call. The kit's comment said why that was enough: "everything after
the first call is the model's own work, which the instance already has". That holds only
if every call lands on the same instance. When the next call lands on another warm
instance holding the same workspace, that instance serves its stale copy.

| Option | Fixes it | Cost | Chosen | Why / why not |
|---|---|---|---|---|
| Re-read on every call | ✅ | one listing per call; only changed generations download | ✅ | One path; the flag and its bookkeeping go |
| Session affinity | ⚠️ best effort on Cloud Run | none | ❌ | Not a guarantee, so the bug stays possible |
| `maxScale: 1` | ✅ | ❌ a second conversation waits | ❌ | Two people using code at once queue |

`refresh` is gone from `ToolContext`, the kit's payloads and the service.

## How it works

```mermaid
sequenceDiagram
    participant K as Kit (one turn)
    participant A as Tools instance A
    participant B as Tools instance B
    participant G as GCS workspace
    K->>A: write_file build.py
    A->>G: push build.py
    K->>B: run_command (B warm, same workspace)
    B->>G: list, download changed generations (D6)
    B-->>K: build.py is there
```

The model's prompt ends on the skills index; when the app offers a tool group that the
conversation does not have, two lines after the list name it (D5). The page draws each
step's request from the segment's `arguments` (D4).

## Consequences

- An app that wants its own tab icon sets `AppConfig.icon`. Legal and the clinic app still
  show chat's icon until they do (HANDOVER).
- The service's warm path now lists the workspace on every call. Watch call latency in a
  large project's workspace. If listing becomes the cost, a cheaper check (a generation
  marker object) replaces it, not a return to the flag.
- Moving-house's `0990f33e` ("reschedule across Plan, Bookings and Budget") had a false
  premise: Bookings, park openings and resupply follow `hike-start`, and the prep budget and
  savings forecast follow `fly`. Its briefing now says so; the row is declined.
  `465dc975` (wrong UTC offset) was wrong too. Alberta has been on UTC−6 all year since
  November 2026, but the assistant's 1 Dec edits had pinned three openings to `-07:00` and
  "4:00 am NZDT". The edits were corrected to 03:00 NZDT through the plan's own changelog.

## Rollout (2026-12-01)

Kit `e1acfdb`, moving-house on `df75327` (it offers no tool group, so D5's follow-up
changes nothing there). The tools services went first. The kit no longer sends
`refresh`, so an old service behind a new kit would never re-read a warm workspace.

| Service | Revision | Notes |
|---|---|---|
| chat's tools service | `lachlancahill-com-sandbox-00008-n5v` | D6 |
| the clinic app's tools service | `caci-sandbox-00003-gcs` | D6, egress off |
| chat | `-00084-g9h` (chat `0d527f4`) | testing's sandbox and app untouched |
| legal | `legal-assistant-00031-rc7` (legal `84ee2fa`) | Terra added |
| fitness | `fitness-00023-lxn` (fitness `64b3045`) | pin only; no OpenAI key |
| moving-house | `moving-house-00048-wpq` (moving-house `6674668`) | Terra, the house icon |
| the clinic app | `-00172-vbn` (`3c0921e`), Terra added | its traffic was pinned to a revision, so a deploy does not move it: switched by hand |

Every app except moving-house also took 0021 (every tab keeps its state) with this pin.
Each start-up log was clean.
