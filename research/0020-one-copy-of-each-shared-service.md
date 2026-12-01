# 0020 — One copy of each shared service, and what a link's mark says

- Date: 2026-12-01
- Status: accepted, built and deployed on 2026-12-01. See the rollout below.

## Context

Moving-house's backlog (2026-12-01) reported that every link in a well-sourced answer
carried the orange globe, which read as "invalid citation". The pages had been fetched.

The cause is in how the kit marks links (research/0075 D18 of the chat app, now the kit's
`static/js/sources.js`). A step from a tool named `web_search`, `fetch_url` or `browse`
always carries `sources`, the addresses it showed the model (`turn.py`, `WEB_TOOL_NAMES`).
The kit's own tools fill it (`tools/search.py`, `tools/sources.record_opened`). Moving-house
and legal each run **their own** search and fetch under those same names, and neither
fills it. So the record is "complete and empty", and every link is marked "not searched
for or opened here".

The obvious fix was a helper each app calls. Lachlan widened the scope instead: **clear the
shared services that are already duplicated across apps**, so the bug cannot recur in a
fourth copy. An inventory (2026-12-01):

| Service | Copies | Where |
|---|---|---|
| Web search (Brave) | 3 | the kit's `tools/search.py`; moving-house `assistant/web.py` + `kit.search` (prices each search onto the turn); legal `tools/research.py` `run_web_search` |
| Page fetch | 3 | the kit's `fetch_url`/`browse`, run on the tools service (`services/sandbox`); moving-house `web.fetch` (httpx, its own private-address guard, 5 MB cap); legal `run_fetch_url` (httpx, its own guard, PDFs through pypdf, a 403 message for legal sites) |
| The tools service's code | 2 | `services/sandbox` here (the clinic app deploys it, 0016 D4) and the chat repo's `services/sandbox` (chat still deploys from it). The application code is identical; only `deploy.sh`, `service.yaml`, `pyproject.toml` and the lock differ |
| Feedback backlog | 3 | the kit's `feedback` family (`suggestions`, the admin page; chat and fitness); legal's `backlog` (the same tool names, its own store); moving-house's `feedback` feature (a tab where people write, `log_feedback`, the assistant's briefing, the personal agent's `/agent` briefing) |

Found and left out, being libraries rather than services: moving-house's
`llm/openai_client.py` for inventory drafts (legal's `llm.py` already goes through the
kit's `stream_completion`). A record of its own if it is wanted.

## Decisions

### D1 — Web search and fetch: the kit's, in every app

| Option | Copies left | Bug class gone | Each app's present difference kept | Chosen | Why / why not |
|---|---|---|---|---|---|
| Each app calls a kit helper to record what its tools showed | 3 | ❌ a fourth copy can forget | ✅ untouched | ❌ | Fixes today's symptom, keeps three searches and three fetch guards to maintain |
| Every app turns on the kit's `web` family; moving-house and legal delete theirs | 1 | ✅ only the kit's tools carry the names | ✅ moved into the kit, below | ✅ | One search, one fetch, one record of what was seen |
| The kit fetches in-process when an app has no tools service | 1 search, 2 fetches | ✅ | ✅ | ❌ | A second fetch path in the kit, and `browse` needs the service's browser anyway |

The apps' present differences, and where each goes:

- **A price on each search** (moving-house, `USD_PER_WEB_SEARCH` onto `context.charges`):
  true of Brave for every app, so the kit's `web_search` charges it for all.
- **Legal's 403 note** ("some legal sites block cloud servers; try another source"): true of
  any site, so it becomes the kit's `fetch_url` wording on a 403.
- **PDFs**: the tools service's fetch reads them already (`MAX_PDF_PAGES`).
- **Moving-house's 5 MB cap and its own guard**: the service has its own; check at build that
  its cap is no looser.

### D2 — Where the tools service runs for an app with none

| Option | Deployments | Isolation | Chosen | Why / why not |
|---|---|---|---|---|
| One shared deployment in `shared-services-lc`, with egress, invoked by moving-house's and legal's service accounts | +1 | ✅ per conversation, as now (`tenancy.py`) | ✅ | 0007 D7's "possible later", now with two users; `nz-law` there already takes ID tokens from other projects (0008 D3) |
| A deployment per app | +2 | ✅ | ❌ | Two more services to deploy and keep current, for no named difference |
| Everyone on the shared one, chat and the clinic app included | −2 | ❌ the clinic app's must stay egress-off in its own project (0016 D4) | ❌ | Chat's runs code against its own bucket. Moving chat later needs a reason that does not exist yet |

`deploy.sh` takes one `CALLER_SERVICE` in the service's own project. The shared deployment
needs a list of callers from other projects. Check at build whether fetch and `browse` need
the `BUCKET` argument. If they do, give the shared deployment a small bucket rather than
adding a no-bucket mode.

### D3 — The tools service's code: one copy, here

The HANDOVER's clean-up item, now in scope. Chat deploys from `services/sandbox` here with
`deploy.sh`, and the chat repo's `services/sandbox` is deleted. Nothing to decide: only one
copy can be the true one, and it is already here.

### D4 — The feedback backlog: one, the kit's

| Option | Copies | Keeps the kit's counting and dedupe (its 0055) | Keeps what people use now | Chosen | Why / why not |
|---|---|---|---|---|---|
| Keep three | 3 | ✅ in the kit only | ✅ | ❌ | The duplication this record exists to clear |
| The kit's `feedback` family everywhere, gaining what the apps use that it lacks | 1 | ✅ | ✅ once built | ✅ | One store and one set of tools. The gaps are named and present |
| Moving-house's feature as the kit's | 1 | ❌ | ✅ | ❌ | Loses the counting and dedupe that the kit's suggestions were built for |

What the kit lacks today, each used now:

1. A page where people write an entry (moving-house's Feedback tab, legal's note).
2. A model logging any problem with the app, not only a limit of its own tools (moving-house's `log_feedback`).
3. Open entries readable by an agent and in the prompt (moving-house's briefing and `/agent`).
4. Marking an entry done from a coding session, which the kit's statuses can already hold.

Accepted after reading both stores and their readers. The kit's signed-in feedback page
and the existing admin triage both use `suggestions` in **each app's own database**.
Moving-house's household can still edit and close entries, and its two agent briefings
read the same open list. Legal keeps the note on the page where it was written; only
admins see saved private conversation examples and answer snapshots. Imports keep IDs,
counts, attribution, timestamps and resolutions, and never overwrite an existing target.
The old collections are left as rollback data, not read or written by the new apps.

### D5 — What a link's mark says

The globe stays (Lachlan, 2026-12-01). Its words change, because "not searched for or opened
here" read as "this link is invalid":

| State | Label now | Label to be |
|---|---|---|
| `unseen` | Not searched for or opened here | Not opened in this chat |
| `unseen`, detail | The model did not find this address with its web tools in this chat, so it may be from memory. Open it and check. | The model did not search for or open this page here, so it may have written the address from memory. The link may well be fine: open it and check. |

The other three states keep their words. Once D1 is built, a fetched page in moving-house or
legal shows "Opened in this chat" with its tick.

## How it works

```mermaid
flowchart LR
    subgraph app[Any app on the kit]
        T[Turn loop] -->|web_search| S[kit search: Brave, priced]
        T -->|fetch_url / browse| C[kit client]
        S --> R[context.sources]
        C --> R
        R --> G[step's sources] --> M[sources.js marks each link]
    end
    C -->|ID token| TS1[tools service: the app's own<br/>chat, the clinic app]
    C -->|ID token| TS2[tools service: shared-services-lc<br/>moving-house, legal]
    TS1 & TS2 -.same code.-> Code[(services/sandbox here)]
```

An app turns on `web` in `AppConfig.tools` and sets the tools service's address in its
environment (0007 D8). The kit's tools record what they showed, the step carries it, and the
page marks each link from that record. No app defines `web_search`, `fetch_url` or `browse`
of its own. At build, `configure` should refuse an app tool that takes one of those names,
because that is exactly how this bug arose.

## Work order and each repo's part

| Step | shared-tools | chat | legal | moving-house | fitness | the clinic app |
|---|---|---|---|---|---|---|
| 1. D5 wording, search price, 403 note, `configure` refusing a web tool name | build | pin | pin | pin | pin | pin |
| 2. D3 one tools service code | `deploy.sh` takes callers from other projects | deploy from here; delete `services/sandbox` | — | — | — | redeploy from the new script, egress off |
| 3. D2 the shared deployment | deploy in `shared-services-lc` | — | grant its account | grant its account | — | — |
| 4. D1 web family on | — | — | `web` on; delete `run_web_search`/`run_fetch_url` and the Brave key's use | `web` on; delete `assistant/web.py`, `kit.search`/`fetch` | — | — |
| 5. D4 one backlog | build the gaps | — | migrate `backlog` | migrate `feedback`; the tab and `/agent` read the kit's | — | check whether it has its own |

Each app deploys straight to production once its suite passes (Lachlan develops on
production). Steps 1–4 close moving-house's backlog entry on the orange globe.

## Implementation notes

- `fetch` and `browse` do not touch the workspace. The shared deploy has no bucket grant
  and exposes only `/fetch`, `/browse` and `/health`. `WEB_TOOLS_BASE_URL` directs just
  the two page tools there; the workspace and code toggles still use `SANDBOX_BASE_URL`.
- Direct fetch streams responses up to 5 MB of decoded content. The prior implementation
  sliced the body only after downloading it.
- Fitness and the clinic app did not offer web tools before 0020 and are not web consumers
  in its work order. They retain their app settings, including the clinic's closed egress.

## Production rollout — 2026-12-01

Kit pin `8e15c7b` serves in all five apps. `web-tools-00001-blf` serves in
`shared-services-lc`. A job running as each consumer fetched and browsed a public
page, with the final URL in both results. Anonymous access returned 403; the same
authenticated callers got 404 from `/run`. Allow time for new invoker grants to
propagate: both initially returned 403 before those checks passed.

| App | Serving revision | Relevant change |
|---|---|---|
| Moving-house | `moving-house-00046-xwf` | Kit web tools and 32 migrated feedback entries |
| Legal | `legal-assistant-00030-vbv` | Kit web tools and 12 migrated backlog entries |
| Chat | `-00083-jmt` | Sandbox `-00007-gg7`, built from this repository; duplicate removed in chat PR 57 |
| Fitness | `fitness-00022-642` | Feedback menu opens the kit's page |
| The clinic app | `-00171-nq4` | Sandbox `-00002-pzl`, still with all traffic routed to its egress-off network; no separate live backlog |

Moving-house's runtime reproduced both reported sources (Canada Post delivery standards
and the GDTA resupply page); both registered as opened and a real Brave search carried a
US$0.005 charge. The original two stored marks were restored from successful fetch
records, without changing the answer text or guessing which other old pages were opened.
The orange-globe backlog entry is done. Browser tests check the live and stored marks;
no signed-in production model turn was needed for these checks.

## Consequences

- An app without a tools service now depends on `shared-services-lc` for web pages, as legal
  already does for NZ law. A cold start there is paid on the first fetch of a conversation.
- Moving-house's ledger keeps pricing searches, through the kit now.
- Revisit D2 if chat's own deployment ever needs no code workspace of its own.
