# 0023 — Remembered effort, accounts from the console, and Astra at `low`

- Date: 2026-12-20
- Status: accepted. Built in the kit and tested (747 kit, 84 browser). Not yet pinned or
  deployed in any app.

## Context

Three items from Lachlan's backlog for the chat app, all of them kit code, so every app on
the kit gets them:

1. A new chat always opened on the effort menu's blank position ("Default"), so someone
   who always works at a level had to pick it again every time.
2. The only way to make an account was the signup page and its invite code. Lachlan wanted
   to make accounts himself from the admin console.
3. GPT-6.3 Astra's blank position sent nothing, which OpenAI treats as `medium`. Astra costs
   4x Sol, and Lachlan wants `low` as its default.

## Decisions

### D1 — What effort a chat opens at

| Option | Fits every model's menu | Survives a model switch | Cost | Chosen | Why / why not |
|---|---|---|---|---|---|
| Keep it as it was: always Default | ✅ | ✅ | none | ❌ | the backlog item |
| One remembered level per user | ⚠️ `max` is off Sol's menu, `xhigh` off DeepSeek's | ❌ a turn on DeepSeek at `none` would wipe Astra's `high` | one field | ❌ | levels are per model, so one value fights itself |
| **One remembered level per model per user** | ✅ | ✅ | one map on the user | ✅ | each model opens where it was last used |
| Remember when the effort is clicked (as the model is) | ✅ | ✅ | a new route and a write per click | ❌ | sending already carries the effort, and temperature and prompt are remembered the same way |

- `users.last_efforts` maps model id to the effort last **sent** on it. "" means Default,
  and it is remembered like any level, so a model whose default changes later opens on the
  new one. Ids hold dots and slashes, so the whole map is written, not a field path.
- The server stores what was chosen. An effort a model does not offer is stored as "".
  `routes/stream.py` now turns an unsupported effort into "" before the turn too. Before,
  it was passed down and dropped by `stream_completion`. Same result, one place.
- A stored conversation still opens at its own effort. The remembered one applies to a new
  chat and to a model picked in the menu. **A model picked mid-chat now opens at its
  remembered level, not the level the chat was on**: switching is "use that model the way
  I use it", and the two menus often differ anyway.
- The page keeps its own copy (`rememberSentEffort` in `composer.js`, called by `turn.js`
  on send), so a new chat opened without a reload is right too.

### D2 — Accounts from the admin console

| Option | Invite code kept secret | Same rules as signup | Chosen | Why / why not |
|---|---|---|---|---|
| Hand out the invite code | ❌ | ✅ | ❌ | what this replaces |
| **A form on `/admin/` posting to `/admin/users`** | ✅ | ✅ shared `new_account_problems` | ✅ | |
| A sign-in link sent to the person | ✅ | ✅ | ❌ | needs email the kit does not send |

- The admin types the first password (shown as text, because it has to be passed on) and a
  cap (default $10, like the signup page). The person changes the password in Settings.
- `routes/auth.new_account_problems` is the one check, used by both: a name, at least 10
  characters, not taken. **Signup now checks it only after the invite code is right**, so a
  wrong code no longer says whether a username exists.
- An app on IAP sign-in makes accounts on first sight and has no passwords. There the form
  is not drawn and the route is a 404.
- The cap parsing the cap form already had is now `_usage_cap`, shared by both forms.
- `.add-suggestion` became `.add-form`, used by both the suggestion form and this one.

### D3 — GPT-6.3 Astra's default effort

| Option | Chosen | Why |
|---|---|---|
| Unset (OpenAI's `medium`) | ❌ | the cost of the most expensive model, by default |
| **`low`** | ✅ | Lachlan, 2026-12-20. A heavier level is chosen per chat, and D1 remembers it |

This is `default_effort="low"` on the model in `llm/models.py`, so every app that offers
Astra sends `low` from its blank position. The menu is unchanged.

## How it works

```mermaid
sequenceDiagram
    participant Page as composer.js
    participant Stream as POST /api/chat
    participant User as users/{id}
    Page->>Stream: model_id, effort ("" or a level)
    Stream->>Stream: effort not on the model's menu → ""
    Stream->>User: last_efforts[model_id] = chosen effort
    Stream->>Stream: turn runs at chosen effort, or the model's default_effort
    Note over Page: rememberSentEffort() keeps the page's copy in step
    Page->>Page: New chat / model picked → effort = last_efforts[model] if on its menu, else ""
```

`/api/bootstrap`'s `settings.efforts` carries the map to the page. The blank position's
caption still names what it sends ("Default: Low" on Astra, after D3).

## Consequences

- Each app has to pin the kit and deploy to get any of this.
- A user who sent once at `max` on Opus keeps getting `max` on Opus until they send at
  another level. That is what was asked for. It does make Opus cost more for them.
- D2 gives anyone holding the admin login a way to make accounts with no throttle. That
  is the same trust the console already has: it sets caps.
