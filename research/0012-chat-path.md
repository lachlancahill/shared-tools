# 0012 — The chat page at an app's own path

- Date: 2026-11-29
- Status: accepted, built for fitness (`HANDOVER.md` 2.3); the clinic app's Ask needs it too (2.5).

## Context

The kit served its chat page at `/`. Two apps already use `/` for something else: fitness's
workout logger, which the phone opens to from the home screen, and the clinic app, where Dash
owns `/` and Ask is one page among its dashboards.

## Decision

| Option | Each app keeps its home | Kit change | Chosen | Why / why not |
|---|---|---|---|---|
| Move each app's home off `/` | ❌ fitness's home-screen app, the clinic staff's bookmarks | none | ❌ | The chat is the newcomer; the apps' homes were there first |
| Mount the whole kit under a prefix | ✅ | every route and every `/api/` URL in the scripts | ❌ | The API's paths do not collide with anything; only the page's does |
| **`AppConfig.chat_path`: the chat page's route, `/` by default; the API stays at `/api/`** | ✅ | one route, a meta tag, `paths.js` | ✅ | The page's own addresses (`?c=`, `?p=`) are made in two scripts; everything else uses `url_for` |

## How it works

`create_app` adds the page's route at `chat_path` under the endpoint `chat.index`, so every
`url_for('chat.index')` (the back link, sign-in redirects) follows it. `_ui.html` puts the
path in `<meta name="chat-path">`, and `static/js/paths.js` builds the page's addresses from
it: `chatUrl({ c: id })` is `/coach?c=…` when the chat is at `/coach`. A test opens a chat at
`/coach` in a browser and checks its address after the first message
(`tests/browser/kit/test_chat_path.py`).

## Consequences

- Links into the chat from an app's own pages use its path (`/coach?skill=debrief&q=…`).
- The kit's routes other than the page (`/api/…`, `/settings`, `/admin/…`, `/projects/…`,
  `/chat-ui/…`, `/static/…`, `/login` in IAP mode) still sit at the root: an app must not
  use those paths for its own pages.
