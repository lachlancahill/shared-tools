# 0009 — The kit's `iap` sign-in

- Date: 2026-11-29
- Status: accepted, built. Its first consumer is legal (`HANDOVER.md` 2.1); fitness,
  moving-house and the clinic app follow.
- Builds: 0007 D5 ("`iap` is built when its first consumer moves").

## Context

Four of the five chat apps sit behind Identity-Aware Proxy on Cloud Run: legal, fitness,
moving-house and the clinic app. Only chat signs in with passwords. Each IAP app reads
`X-Goog-Authenticated-User-Email` itself today, and each keeps a second check of its own
(legal's two-address allow-list, the clinic app's staff-access record), so a mistaken IAP
grant still meets a closed door (legal 0014 §3). The kit had only chat's password mode.

## Decisions

### D1 — How an app asks for IAP

| Option | One setting | Keeps the app's own policy | Chosen | Why / why not |
|---|---|---|---|---|
| `auth_mode = "iap"` plus an allow-list setting | ⚠️ two | ⚠️ a list only | ❌ | The clinic app's policy is a Firestore record, not a list |
| **`AppConfig.iap_allows: Callable[[str], bool] \| None`** | ✅ | ✅ any rule | ✅ | `None` is the password mode; a callable is both the switch and the second door |
| Trust IAP alone | ✅ | ❌ | ❌ | Every app has a second door today, and a stray IAP grant is easy to make |

### D2 — Where the identity comes from

| Option | A cookie can name someone | Stale cookie locks a user out | Chosen | Why / why not |
|---|---|---|---|---|
| Flask-Login `request_loader` only | ⚠️ a forged-or-leftover session's `_user_id` is never asked, but… | ❌ Flask-Login reads a `remember_token` cookie *instead of* the request loader | ❌ | Two apps run locally share `localhost`, so chat's cookie would 403 legal |
| **Both loaders answer from the header and ignore the id they are handed; the remember cookie is looked for under a name nothing sets** | ✅ never | ✅ never | ✅ | Every Flask-Login path reaches the header; documented config, no private API |
| A `before_request` that sets `g._login_user` | ✅ | ✅ | ❌ | Leans on Flask-Login's internals |

The header must be `accounts.google.com:<address>`; the address is lowercased and refused
if it holds a `/`, because it becomes the user's document id.

### D3 — The user document

| Option | Chosen | Why |
|---|---|---|
| Made by an admin before first use | ❌ | An extra step per person, and the app's callable already decides who may come in |
| **Made on first sight with Firestore `create`; a loser of a race reads the winner's** | ✅ | Two cold instances serving the same first visit cannot overwrite each other's settings |

The id and username are the address, so `ADMIN_USERNAME` is the admin's address in an IAP
app. No password field; `usage_cap` 0 means no cap, as for chat's users.

### D4 — What the password mode's pages become

| Page | In IAP mode | Why |
|---|---|---|
| Login form, signup, password change, log out | absent (the `auth` blueprint is not registered); the menu's Log out and the settings' Password card hidden | IAP signs people in and out |
| `/login` | **redirects to `next`** (local paths only) | When IAP's own session lapses it can answer the page's fetches with 401 (or a redirect the fetch cannot follow), and on a 401 `csrf.js` goes to `/login?next=…`; that navigation signs in again through IAP and lands back where the person was |
| `/api/csrf` | a kit route both modes get | The page's stale-token recovery needs it everywhere |
| Not signed in | 403, never a redirect to a login page | There is no login page |
| `ACCOUNT_CREATION_SECRET` | read only by a password app (`constants.invitation_secret()`, at `create_app`) | An IAP deployment need not hold a secret it cannot use |

CSRF stays on: IAP's own cookie rides on a cross-site post just as a session would.

### D5 — Running locally

Off Cloud Run there is no IAP and so no header. `LOCAL_IAP_EMAIL` stands in for it (legal's
`LOCAL_USER_EMAIL`, now the kit's), still passed through the app's callable. It is ignored
whenever `K_SERVICE` is set, so a deployment can only be signed into by IAP.

## How it works

```mermaid
sequenceDiagram
    participant B as Browser
    participant I as IAP
    participant K as chat-kit (Flask-Login)
    participant A as app's iap_allows
    participant F as Firestore users
    B->>I: request (+ IAP cookie)
    I->>K: request + X-Goog-Authenticated-User-Email
    K->>K: iap_email(): issuer, lowercase, no "/"
    K->>A: allowed?
    A-->>K: yes / no (403)
    K->>F: get, else create (race: read the winner's)
    K-->>B: page / API answer
```

An app turns it on by passing `iap_allows=` to its `AppConfig` and deploying with IAP as the
service's only invoker (`--iap`, no `allUsers`). Nothing else changes: every route still
uses `login_required` and `current_user`.

## Consequences

- The header is trusted because IAP is the only way in. A deployment that also allows
  unauthenticated invocation would let anyone send the header: the deploy script must not.
  Verifying IAP's signed JWT (`X-Goog-IAP-JWT-Assertion`) would remove that dependence; no
  app does it today, and it is the thing to add if an app ever needs a second ingress.
- Tests: `tests/kit/test_iap.py` (header parsing, refusals, cookies ignored, a stray
  remember cookie, absent pages, the first-visit race) and
  `tests/browser/kit/test_iap_page.py` (the page with no password controls).
