# 0021 — Every tab keeps its state

- Date: 2026-12-01
- Status: built in chat-kit. Consumer changes and rollout are tracked separately below.

## Context

From moving-house's backlog (2026-12-01): Lachlan changed the model, went to the Plan tab,
came back, and the old model was selected. Text typed in the composer was lost the same
way. He wants **every tab stateful**, not just the previous one, made easy by the kit and
built on an existing library where one fits.

Today:

- The kit remembers a person's model only **on send** (`User.remember_settings`, from
  `routes/stream.py`). A change of the picker that is not followed by a message is lost.
- The bar's tabs are plain links to each tab's root. The Assistant tab opens a new chat, not
  the one you were in.
- Nothing keeps a field's value across a page load. Moving-house's `base.html` has its own
  `textarea[data-draft]` script (its 0015), used by its Feedback box only.

What "stateful" covers: everything you can see and set on a page. That is where you were in
the tab, what you typed, what you chose, what you opened and how far you scrolled.

## Decisions

### D1 — How every tab keeps its state

| Option | Every tab, no per-page work | Survives a phone evicting the page | Fresh data on return | Works with IAP and Dash | Chosen | Why / why not |
|---|---|---|---|---|---|---|
| Keep each tab alive in a hidden frame (an app shell) | ✅ | ❌ all lost | ❌ the Plan shows its state from before the assistant changed it | ❌ IAP's Google sign-in refuses to be framed, so an expired session is a blank tab | ❌ | "Fully" stateful in memory only, and every page would need a bar-less mode |
| Turbo Drive or htmx's boosted page cache | ⚠️ | ❌ | ✅ | ❌ takes over every page's scripts, Dash's too | ❌ | Restores a page only on back or forward; a tab click is a fresh visit |
| The browser's back-forward cache | ✅ | ❌ | ❌ | ✅ | ❌ | Back and forward only |
| **A state layer in the kit's bar script**: each tab returns to its last address, and each page's state is saved as you leave and restored when it loads | ✅ for fields, folds and scroll; JS state through the URL | ✅ kept in storage | ✅ the page is drawn fresh and your state goes over it | ✅ Dash through its own `persistence` | ✅ | Every app's every page loads `nav.js` already (0017), so one module covers them all |

**Libraries.** Fields are kept by GitHub's `@github/session-resume`: small, no dependencies,
saving on `pagehide` and restoring on `pageshow`, with a `selector` and a `storage` option.
Vendored like the kit's other UI libraries (`scripts/build_ui_vendor.sh`). Check at build:
that the vendored version takes `storage` (its npm README omits it; the repository's
documents it), and whether fields need an `id`. Dash pages use Dash's own component
`persistence` (`persistence_type="session"`), because a value set from outside a Dash input
does not reach Dash's state. Nothing else needs a library: the tab addresses, folds and
scroll are a few lines each.

### D2 — What is kept, and where

| State | Kept by | Where | For how long |
|---|---|---|---|
| Where you were in each tab | the bar: the tab's link points to its last address | `sessionStorage`, one key per tab | This browser tab's session |
| Form fields: inputs, selects, checkboxes | session-resume, **every field unless marked `data-kit-forget`**; never passwords, files or hidden fields | `sessionStorage`, per address | This session |
| Text in a textarea: a draft (D4) | session-resume with `localStorage` | per address | Until sent or cleared |
| Open folds (`<details>`) | the bar script | `sessionStorage`, per address | This session |
| Scroll position | the bar script | `sessionStorage`, per address | This session |
| State held in a page's JavaScript (a map's view, a chosen panel) | the page writes it into its address (`history.replaceState`) | the URL, so the tab's last address carries it | As long as the address |
| The model | the server, per person (D3) | Firestore | Until changed |

**A control that saves itself is the server's state, not the page's.** Restoring one and
firing its `change` would write an old value over whatever the other person or an agent
changed since: moving-house's budget scenario form and inventory disposition select post on
`change` (found 2026-12-01, before the first commit). So the kit never keeps:

- a field carrying an htmx write itself (`hx-post`, `hx-put`, `hx-patch`, `hx-delete`, whose
  default trigger on a field is `change`);
- a field inside an element carrying a write whose `hx-trigger` names `change`, `input` or
  `keyup`.

A field in a form that writes only on submit is kept, so a draft in an htmx form survives.
An `hx-get` is a read, so a filter that refetches on restore is kept. A control wired to save
on change by plain JavaScript cannot be seen this way, and must be marked `data-kit-forget`.
Every app's record says which of its controls those are.

Opt-out rather than opt-in, so "easy" means an app does nothing. The tab you are already on
still goes to its root when clicked, as the way back to a tab's start. A path the clinic
app's page claims (0019 D1's `kit-navigate`) updates its tab's last address too.

### D3 — The model is remembered per person when it changes

| Option | Chosen | Why / why not |
|---|---|---|
| On send only, as now | ❌ | Loses a choice made before leaving the page |
| **On change**: the picker saves the person's `last_model_id`, and in an open chat, the chat's model | ✅ | A new chat opens on your own last choice. A shared chat keeps one model, whoever changed it last |
| In the browser only | ❌ | Laptop and phone would differ, and the server already holds it |

### D4 — Drafts are part of the state

The chat composer is a textarea, so D2 keeps it: one draft per conversation and one for a
new chat, cleared on send. Files staged in the composer are not kept; they are uploads, not
state. Moving-house's `data-draft` script is deleted, its job now the kit's. Drafts use
`localStorage`, as moving-house's did, so they survive the browser closing.

## How it works

```mermaid
sequenceDiagram
    participant P as Plan page
    participant N as nav.js (every page)
    participant S as Storage
    participant A as Assistant page
    Note over A: typing, model changed (saved to the server now, D3)
    A->>N: pagehide
    N->>S: fields, folds, scroll for /assistant/?c=123; tab "Assistant" = /assistant/?c=123
    N->>P: click Plan → its last address
    P->>N: pageshow
    N->>S: restore Plan's fields, folds, scroll
    Note over P: click Assistant
    N->>A: /assistant/?c=123 (the tab's last address)
    A->>N: pageshow
    N->>S: restore the draft and scroll. The model comes from the server
```

A page is always drawn fresh by the server, then the person's state goes over it. A turn
still streaming when you left keeps running on the server, and its answer so far shows when
you return (`data/live.py`).

## Consequences

- State is per browser: the model follows you between laptop and phone (D3), the rest does
  not.
- A restored field can hold an unsent edit made against older data, for example a budget
  line's form. That is what "stateful" means here. A form that must not be restored is marked
  `data-kit-forget`.
- A page that keeps state only in JavaScript, and not in its address, loses it. Each app's
  record says which of its pages had to move state into the address.

## Kit implementation

- Each inactive tab stays a real link. The bar records the full same-origin address
  (including query and fragment) when leaving or hiding a page, and records claimed
  paths without taking over `kit-navigate`. The marked tab still links to its root.
- `@github/session-resume` 0.5.2 is pinned and bundled locally. It accepts `storage`,
  but needs IDs and skips controls without a form in the published build. The vendoring
  patch lets the kit supply stable keys without changing the DOM, saves the actual
  checkbox/radio state, and makes restoration non-destructive. A snapshot replaces the
  previous one, so clearing a draft removes it. Use an explicit `id` when controls or
  folds would otherwise be indistinguishable after a reorder.
- A control that saves itself through htmx (D2) is left out of both the snapshot and the
  restore, so nothing is restored that could fire a write (`savesItself` in
  `page-state.js`; `hx-` and `data-hx-` spellings).
- `data-kit-forget` can mark a field or an enclosing form/section. Passwords, files
  and hidden inputs are excluded without markup. A native form submission clears that
  form's snapshot, not other drafts on the page. Browser keys are scoped to the app and
  viewer so a second sign-in does not restore the first person's drafts.
- The chat opens its composer draft before the conversation fetch finishes, then
  restores folds and the reading place after rendering the fresh transcript. Drafts
  switch with the conversation even when there is no page load. The picker uses an
  authenticated, CSRF-protected write that can outlive navigation. For an open chat the
  personal default and shared conversation model are written together; sending no
  longer overwrites either model.
- The settings page keeps the prompt it is editing in `?prompt=…`, so its draft is
  restored into that prompt, never into another one or the new-prompt editor.

## Each repo's part

| Repo | Part |
|---|---|
| shared-tools | Built: D1–D4 in the kit, including the vendored field snapshots and saving the picker on change |
| chat, legal, fitness | Pin and deploy; check each page for state held only in JavaScript |
| moving-house | Pin; delete `base.html`'s `data-draft` script; the map's view into the address (its 0036) |
| the clinic app | Pin; `persistence` on its Dash inputs; check claimed paths update their tab |
