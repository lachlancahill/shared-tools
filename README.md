# shared-tools

Python libraries, and the chat kit every chat app is built on:

- **chat-kit**: a whole chat app as one Flask factory - page, turn loop, providers,
  conversations, uploads, projects, sign-in, admin
  ([research/0007](research/0007-chat-kit.md), [its README](packages/chat-kit/README.md)).
  An app is its environment, an `AppConfig`, and its own tools.

- **legal-core**: dependency-free citation parsing/resolution and decision-text parsing.
- **legal-corpus**: read-only snapshot loading, keyword/vector search, graph queries,
  reading in context, and citation/quotation checking. Depends on legal-core,
  DuckDB, LanceDB, PyArrow and NumPy. Imports these only when their modules are used.
- **nz-law**: the client of the NZ law service, its API version, and the NZ skill's text
  and six tool contracts. httpx and google-auth only
  ([research/0008](research/0008-nz-law-service.md)).
- **services/nz-law**: the NZ law service. It holds the New Zealand corpus for every app,
  on Cloud Run in the `shared-services-lc` project, and answers the tools, the citation
  check and the reader pages over HTTP ([its README](services/nz-law/README.md)).
- **claude-plan**: spends a Claude plan before an Anthropic API key, through Claude Code
  ([research/0024](research/0024-claude-plan.md)).
- **plan-usage**: how much of a Claude and a ChatGPT plan is used, which has more to spare,
  and how to show it
  ([research/0025](research/0025-plans-behind-a-proxy-and-their-usage.md)). No dependencies.
- **photo-ocr**: reads the text in phone photos of printed pages, and packages a
  non-default agent tool. It is the only package that calls a model itself
  ([research/0004](research/0004-photo-ocr.md)).

The legal libraries were extracted from the private legal-assistant project. The code is
public; **no corpus, judgment PDFs, NZLII cache or credentials are included**.
The default profiles name a private bucket. Knowing its name grants no access.
Consumers need their own read-only GCS role and application default credentials;
tests use small local snapshots with no network. NZ reader fixtures are invented.

## Develop

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run main.py  # import smoke check, no corpus load
uv run --group browser pytest tests/browser  # chat-kit's page; BROWSER=webkit or firefox too
```

Read [`research/README.md`](research/README.md) before changing the boundary.

## Read a snapshot

```python
from dataclasses import replace
from legal_corpus.profile import NEW_ZEALAND
from legal_corpus.snapshot import Corpus
from legal_corpus.reader import read
from legal_corpus.search import Filters, keyword_search
from legal_corpus.verify import verify

# An absolute local directory, or gs://bucket/prefix. No credentials are stored here.
profile = replace(NEW_ZEALAND, corpus_uri="/absolute/path/to/nz-corpus")
corpus = Corpus(profile)
results = keyword_search(corpus, '"discovery"', Filters(kind="legislation"))
passage = read(corpus, "HCR r 8.4")
checked = verify(corpus, "The rule is HCR r 8.4.", set(passage.unit_ids))
```

The directory has `current.json` with a `snapshot` relative path, naming an immutable
snapshot of graph parquet files, `manifest.json`, `syllabus.json`, and a LanceDB
`search/units` table. `snapshot.TABLES` lists required graph columns. Graph metadata
is loaded into memory; paragraph text stays in LanceDB, queried in place on GCS.
SQL access is sealed against file/network access after load. Each query has its own
DuckDB cursor. The consumer owns caching, reloads and lifetime; the library has no
process-wide corpus singleton.

`CANADA` uses `CORPUS_URI` if set; `NEW_ZEALAND` defaults to that URI's `/nz` prefix.
Use `dataclasses.replace` for another snapshot location or consumer-specific links.
The default links are the tutor's reader routes; a different app must replace
`link_prefix` or render its own citation targets, not assume those routes exist.

## Semantic search and checking

`semantic_search` and `semantic_groups` require keyword-only `embed_query` and
`rerank` callables. They return `(text_or_groups, cost_usd)`; embedding returns
`(vector, cost_usd)` and reranking returns `(scores_in_document_order, cost_usd)`.
The embedding must match the published index's model and dimensions. The current
index uses Qwen3-Embedding-8B, 1024 dimensions, and Qwen3-Reranker-4B. Provider
credentials, prompts, network calls and charging belong to the consumer.

`read` returns text and unit ids. Keep those ids per turn: `verify` marks an unread
pinpoint even when it exists. `check_conversation` carries reads and cited cases
forward for short-form references. Each check is against one corpus: for an answer
citing Canadian and NZ law, check it against each and `merge` the two lists (the
citation that resolved wins). `mentions_nz(texts)` says whether a conversation is worth
the NZ check. `views.case_view` and `views.provision_view` are a reader page's data.

Checks establish that citations resolve, pinpoints exist, quotations occur there,
and passages were read; they flag dissent, revocation and known negative treatment.
**They do not establish that a passage supports the model's legal proposition, or
that the corpus is complete or current.** Inspect `Citation.status` and `badges`,
not just a count of resolved citations.

## Read a photo

```python
from photo_ocr.reader import read_photo

reading = read_photo(image_bytes, api_key=deepinfra_key)
reading.for_model()  # text for an agent, with its warning; charge reading.cost_usd
```

One call costs about US$0.0007 for a full page and at most `MAX_COST_PER_PHOTO_USD`. A local
classifier first turns a sideways or upside-down page upright; it does not fix skew, and it
loads on the first photo rather than on import (about 80 MB of memory). Each photo then goes
to DeepInfra on a model marked "Zero retention". `photo_ocr.skill` holds the
instructions and `read_photo` contract, importing neither Pillow nor httpx. Offer it as an
opt-in tool group: the consumer finds the image, enforces access and limits calls.

**A reading can hold plausible wrong words with no sign of them.** It is not a verified
transcription; keep `for_model`'s warning in front of any agent that uses it.

## chatgpt-plan

`chatgpt_plan.plan.Plan` sends an OpenAI Responses call to a ChatGPT subscriber's plan first
("Sign in with ChatGPT" plan usage: the ordinary Responses API with an OAuth token) and to the
consumer's API-key client when the plan cannot take it. The consumer passes its Firestore
client and the path of the one document that holds the shared tokens; the package names no
project, database or document. `chatgpt_plan.sign_in.sign_in` is the browser half, run on a
laptop. See research/0005 for the refresh lease and what falls back.

## Consume from Git

`nz_law.skill` packages NZ-only research instructions (`prose()`) and six tool
contracts (`TOOLS`), and `nz_law.client.NZLaw` calls the service that answers them.
Consumers adapt these to their tool dispatcher and enforce their own permissions,
read history, model charges and checker display. There is no NCA comparison canon
tool in this skill (the service answers the tutor's `nz_canon` too). The Markdown
resource is included in the wheel.

Consumers pin **every** shared-tools package they use to the same published commit,
using uv git sources with `subdirectory = "packages/<name>"`. During
development, uv editable path sources can point at this checkout. Do not deploy a
consumer lock that still names a path outside its Docker build context.

No licence has been selected yet; public visibility is not a licence grant. The exception is
the bundled classifier in `packages/photo-ocr/src/photo_ocr/models/`, which is Apache-2.0 and
keeps its own licence beside it, and what chat-kit vendors, whose licences are in
`packages/chat-kit/src/chat_kit/ui/vendor/LICENSES.md`.
