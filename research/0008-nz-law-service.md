# 0008 — NZ law as a shared service, in its own GCP project

- Date: 2026-11-29
- Status: accepted; built and deployed (see "As built"). Builds 0007 D11 and changes where it lives.
- Changes: 0007 D11 ("the service belongs with the corpus: the legal app … builds it"). It is
  built here and deployed to a new project, `shared-services-lc`.

## Context

0007 D11 leaned towards holding the New Zealand corpus in one service, so chat apps stop
loading it in their own process: +600 MiB to 1.2 GiB per instance, 10–18 s on the first NZ call
of every cold instance, and DuckDB, LanceDB and PyArrow in every image (chat research/0062).
Lachlan (2026-11-29) asked for it to be built now, in a new shared-services GCP project, with
every repo that reads NZ law moved onto it.

Two apps read NZ law: chat (through the kit's `nz-law` group) and legal-assistant (its own
seven NZ tools, an NZ pass inside its Canadian citation check, and NZ case and provision pages).
The corpus and the jobs that build it stay in `nca-tutor-lc`, owned by the legal repo.

## Decisions

### D1 — What the service covers

| Option | Who gains | Cost | Chosen | Why |
|---|---|---|---|---|
| **New Zealand only** | chat drops the corpus and its libraries entirely; legal stops loading NZ | one service, seven tools, a check and two page views | ✅ | Both consumers read it; it is what 0007 D11 asked for |
| Canada as well (one service or a second one) | legal only | legal reads Canada in a dozen places (syllabus, exams, drills, research tools, reader pages) | ❌ | One consumer, so nothing is shared, and legal keeps its in-process corpus for Canada either way. Revisit if a second app needs Canadian law |

### D2 — Where it runs

| Option | Isolation | Who owns it | Chosen | Why |
|---|---|---|---|---|
| In `nca-tutor-lc`, beside the corpus (0007 D11) | ⚠️ chat's calls land in the tutor's project | the legal app | ❌ | Lachlan: a shared service belongs in a shared project |
| In `lachlancahill-com`, beside chat | ⚠️ | the chat app | ❌ | Same, the other way round |
| **A new project, `shared-services-lc`** | ✅ its own billing line, service accounts and secrets | shared-tools | ✅ | Future shared services for personal apps can live here too (0007 D7's "one deployment for Lachlan's personal apps"). Never the clinic app's: its data stays in its own project |

us-central1, next to the corpus bucket and both apps (no cross-region reads, no egress charge).
The corpus stays in `gs://nca-tutor-lc-corpus`; the service's account gets `objectViewer` on it,
granted in `nca-tutor-lc`. The bucket holds only published law, so the grant is not narrowed
to `nz/`: a prefix condition must also cover listing, and a wrong one fails in production only.

### D3 — The API

| Question | Choice | Why |
|---|---|---|
| Transport and auth | HTTP on Cloud Run, `--no-allow-unauthenticated`; callers send an ID token minted for the service's URL | As the sandbox (chat 0023): IAM is the control, no shared secret to leak. Invokers: chat's and legal's runtime accounts |
| Tools | `POST /v1/tools/<name>` with the tool's arguments; answers `{text, unit_ids, cost}` | One shape for all seven. `unit_ids` feed each app's read history; `cost` is the embedding and rerank charge, billed by the app to its turn |
| The citation check | `POST /v1/check` with a conversation's messages; answers every answer's citations in full, plus the snapshot | The kit checks NZ answers; legal merges these with its Canadian pass (D5) |
| Reader pages | `GET /v1/case`, `GET /v1/provision`: the data a reader page shows | Legal's NZ pages; the assembly moved to `legal_corpus.views`, which legal also runs in-process for Canada, so both pages are built by one function |
| Version skew | Every call carries `NZ-Law-API: 1`; the service refuses any other with 409 | A kit and a service from different commits fail loudly instead of disagreeing about a shape |
| Semantic search's model calls | In the service, with its own DeepInfra key in the project's Secret Manager | The vectors must match the producer's recipe exactly; one copy of it instead of two |

### D4 — Where the client and the tool contracts live

| Option | Chosen | Why |
|---|---|---|
| A client copied into each app | ❌ | Two copies of the auth and the version check |
| In `legal-corpus` | ❌ | Installing it brings DuckDB, LanceDB and PyArrow, which is what the service exists to remove |
| **A small package, `nz-law`: the client, the version, the six tool contracts and the skill text** (moved from `legal_corpus.nz_skill`) | ✅ | httpx and google-auth only. The kit builds its tool list without the network, and the contracts sit beside the API they call |

### D5 — Mixed Canadian and NZ answers in legal

Legal's checker ran an NZ pass inside `verify` against an in-process NZ corpus.

| Option | Chosen | Why |
|---|---|---|
| Keep the NZ corpus in legal for the checker | ❌ | Legal would still load the corpus the service exists to hold |
| **Check each corpus on its own and merge: `verify.merge(canada, nz)`** | ✅ | The merge rule is the one `verify` already used (the citation that resolved wins where two mark the same words). `verify`'s `nz` argument goes, so there is one way to combine them, in-process (legal's scripts) or over the service (the app) |

`nz_needed` becomes `mentions_nz`, a plain test: legal calls the service only for a conversation
that mentions New Zealand, as it loaded the corpus only then.

## How it works

```mermaid
flowchart LR
  subgraph lc["lachlancahill-com"]
    chat["chat (chat-kit, nz-law group)"]
  end
  subgraph nca["nca-tutor-lc"]
    legal["legal-assistant (Canada in-process)"]
    ingest["NZ ingest job (weekly)"]
    bucket[("gs://nca-tutor-lc-corpus/nz")]
  end
  subgraph ss["shared-services-lc"]
    svc["nz-law (Cloud Run): corpus in memory, hourly reload"]
    key[["DEEPINFRA_API_KEY"]]
  end
  chat -- "ID token, NZ-Law-API: 1" --> svc
  legal -- "ID token, NZ-Law-API: 1" --> svc
  ingest --> bucket
  svc -- "objectViewer" --> bucket
  svc --> key
```

- **The service** (`services/nz-law`) loads `current.json`'s snapshot before it answers its
  startup probe, so a cold start is paid once, by the service, not by every app instance.
  It reloads at most hourly, under a lock, as the kit did (chat 0062 measured the peak of a
  reload at 1.2 GiB, hence 2 GiB). It scales to zero.
- **A tool call**: the app's adapter calls `NZLaw.tool(name, arguments)`; the service runs
  the `legal_corpus` function and returns text, the units it showed and the charge. The kit
  and legal record `unit_ids` as read and bill `cost`, as before.
- **A check**: chat posts the conversation and draws the citations as it did (link and
  JavaScript offsets are the app's). Legal checks Canada in-process, posts the conversation
  only if it mentions New Zealand, and merges per answer.
- **Environments**: `nz-law-testing` serves chat's testing deployment; `nz-law` serves chat's
  production and legal (which has only production). `services/nz-law/deploy.sh` deploys
  either and sets the invokers.

## Consequences

- The kit no longer depends on `legal-corpus`; an app offering `nz-law` must set
  `NZ_LAW_URL`, or `create_app` refuses to start.
- A shape change in the API is a version bump: change `API_VERSION`, deploy the service, then
  bump the apps' pins. Between the two, NZ calls fail loudly rather than wrongly.
- Chat's runtime account loses its read grant on the corpus bucket; the service's account and
  legal's (for Canada) keep theirs.
- The first NZ call after the service has been idle still takes the load (about 10–18 s); it is
  now one cold start for every app instead of one per app instance.

## As built, 2026-11-29

| Where | State |
|---|---|
| `shared-services-lc` | Created on "My Billing Account 1", us-central1; Run, Build, Artifact Registry (`services`, cleaned to 5 recent), Secret Manager; a NZ$20 monthly budget (the account bills in NZD) |
| `nz-law` / `nz-law-testing` | `-00001-vqw` / `-00002-2sq`, image `7cdd60c36c3f`, API 1. Smoke-tested (`smoke.sh`), a semantic search billed $0.00036 |
| chat testing | `-testing-00241-bz8` (chat `be3c59a`, pins `02762b2`): a job as `chat-app@` read and checked through the kit's code |
| chat production | **Not moved**: still the pre-kit build, reading the corpus itself. It moves with chat 0079's promotion, by `scripts/deploy.sh production` (chat 0080) |
| legal-assistant | `-00026-sh7` (legal `aa1b1ab` on its `chat-ui` branch): a job as `legal-app@` ran an NZ tool, an NZ page and a mixed check |

Found while deploying:

- Cloud Run's front end answers `/healthz` itself (a Google 404), so the probe path is `/health`.
- The corpus bucket's policy has conditional bindings, so a grant on it needs `--condition=None`.
- A new project's owner can be refused for a minute or two after creation (IAM propagation).

Still to do: after chat production is on the kit, remove `chat-app@`'s and the Compute Engine
default account's `objectViewer` on the corpus bucket (chat 0080).
