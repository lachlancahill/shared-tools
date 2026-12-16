# A fresh sandbox build cannot start its browser — 2026-12-17

## Symptom

Both chat sandboxes were rebuilt from `services/sandbox` at `c5329f3` with the chat app's
`deploy_sandbox.sh`. Every smoke check passed except one:

```
FAIL  render reports a page's error and screenshots it (got 'False False The browser could
not open the dashboard (CamoufoxNotInstalled: Camoufox is not installed at
/root/.cache/camoufox/browsers/official/159.0-beta.48-712e6b1c. Please run `camoufox fetch`
to install.).')
```

`browse` still answered 200, so only a check that drives the browser shows it.

## What is known

- The image built on 2026-12-01 (digest `sha256:6336f268…`) passes every check. Rolled back
  to it on both services, the smoke test passed in full.
- `uv.lock` pins the camoufox **library** at 0.5.5, and nothing in `services/sandbox` has
  changed since that image was built.
- The **browser** is not pinned. The Dockerfile runs `python -m camoufox fetch`, which
  downloads whatever build upstream serves on the day. The library then looks for the build
  it expects (`159.0-beta.48-712e6b1c`) and does not find it.

So the image cannot be rebuilt reproducibly: the same commit built on a different day gives
a different browser. Not yet checked: which build `fetch` downloaded, and whether 0.5.5
accepts a version argument to `fetch`.

## Fix (not done)

Pin the browser build the library expects in the Dockerfile's fetch step, or move the
library forward to match what `fetch` now serves. Then rebuild and run
`smoke_sandbox.sh` before moving traffic.

**Until then, do not rebuild the sandbox.** Both chat sandboxes run the 2026-12-01 image by
digest. A rebuild deploys a sandbox whose dashboard checks fail.
