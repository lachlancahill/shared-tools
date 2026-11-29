# nz-law service

The New Zealand corpus behind one HTTP API, for every app that reads NZ law
(chat through chat-kit's `nz-law` group, and legal-assistant). Design and reasons:
[research/0008](../../research/0008-nz-law-service.md).

| Call | Does |
|---|---|
| `POST /v1/tools/<name>` | one of `nz_law.skill.TOOLS`, or the tutor's `nz_canon`: `{text, unit_ids, cost}` |
| `POST /v1/check` | `{messages}`: every answer's citations checked, and the snapshot |
| `GET /v1/case?case_id=` | a case's reader page data, or 404 |
| `GET /v1/provision?statute_id=&section=` | a provision's, or 404 |
| `GET /health` | the startup probe; answers once the snapshot is loaded (`/healthz` is reserved by Cloud Run) |

Every `/v1` call sends `NZ-Law-API: <nz_law.client.API_VERSION>`; anything else gets 409.
Apps call it with `nz_law.client.NZLaw(url)`.

## Where it runs

Cloud Run in `shared-services-lc` (us-central1), scale to zero, 2 GiB gen2. Callers
authenticate with an ID token for its URL; only their runtime accounts hold
`run.invoker`:

| Service | Callers |
|---|---|
| `nz-law-testing` | chat-testing (`chat-app@lachlancahill-com`) |
| `nz-law` | chat (`chat-app@lachlancahill-com`), legal-assistant (`legal-app@nca-tutor-lc`) |

Its own account, `nz-law@shared-services-lc`, reads `gs://nca-tutor-lc-corpus` and the
`DEEPINFRA_API_KEY` secret; nothing else. Ingress is `all` because Cloud Run's
`internal` does not admit other projects' services: IAM is the control.

## Run and deploy

```bash
uv run services/nz-law/main.py                  # locally on :8090, with your ADC reading the bucket
./services/setup_project.sh                     # once: project, billing, APIs, images, budget
./services/nz-law/deploy.sh testing --bootstrap # once: account, corpus grant, secret
./services/nz-law/deploy.sh testing             # from a clean commit
./services/nz-law/smoke.sh testing
./services/nz-law/deploy.sh production
```

A change to a request or response shape bumps `API_VERSION`: deploy the service, then
move the apps' pins to the same commit. Between the two, NZ calls fail with 409.
