# 0013 — An app's live status in the prompt, and a fixed theme

- Date: 2026-11-29
- Status: accepted, built for fitness (`HANDOVER.md` 2.3).

## Context

Fitness's coach told the model, every turn, what the app's data says now: a session in
progress (with its id), the last session and how long ago, the next template in the
rotation, the last bodyweight (fitness 0003 decision 7, 0008). The kit's prompt is a fixed
preamble plus per-conversation layers; nothing in it can carry state that changes between
turns of one conversation. And fitness is dark only: it is used on a phone in a gym.

## Decisions

### D1 — Where live app state goes

| Option | The model knows without asking | Cache | Chosen | Why / why not |
|---|---|---|---|---|
| A base tool (`today`) the model calls | ⚠️ only if it thinks to | ✅ | ❌ | The coach answered "what's next?" from this every time; an extra call per turn for it is the coach's old behaviour made slower |
| In `about` | ❌ fixed text | ✅ | ❌ | It changes |
| **`AppConfig.status(user_id) -> str`, a `# Now` layer at the very foot of the prompt, built once per turn** | ✅ | ⚠️ only what follows it (the thread) re-caches, and only when it changed | ✅ | The coach's own prompt did exactly this; nothing is worse than before |

It is computed when the turn starts and fixed for its tool loop, as every other layer is,
so iterations within a turn keep their cache.

### D2 — A fixed theme

`AppConfig.theme`: `""` (each person chooses, as before), `"light"` or `"dark"`. Fixed, the
head script applies it whatever was stored, and the three places that offer a choice (the
account menu, Settings, the search palette) do not. The kit's dark palette is used as it is:
its colours are held to AA by its tests, and fitness's own pages keep their own stylesheet.

## Consequences

- An app's status must be cheap: it runs before every turn and on every conversation load
  (the context meter's estimate).
- Tests: `tests/kit/test_app_tools.py` (the layer), `tests/browser/kit/test_chat_path.py`
  (dark, with no choice offered).
