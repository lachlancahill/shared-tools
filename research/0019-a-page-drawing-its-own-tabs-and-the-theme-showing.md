# 0019 — A page that draws its own tabs, and the theme showing in a cookie

- Date: 2026-11-30
- Status: accepted, built in chat-kit (`nav.js`); the clinic app on it (its research/0211).
- Supersedes in part: 0017 D2 (every tab a page load) and 0017 D6 (the cookie holds the
  choice, `""` for System).

## Context

The clinic app's first build on the bar (0017) had two faults that belonged to the kit
(the clinic's 0209, found 2026-11-30):

- **A switch between workspaces reloaded the page.** Its workspaces are panels of one
  Dash page; 0017 D2 made every tab a link, so a switch became a load, about a second,
  and the load dropped the filters, which must carry from one workspace to the next.
- **Light and dark disagreed between the kit's pages and Dash.** The cookie held the
  *choice*, and only when one was made. A choice made before 0017 sat in storage with no
  cookie behind it, so the dashboards drew light under a dark bar. "System" on a dark
  phone was dark on Ask and light on the dashboards, because the server cannot see the
  system's theme and drew light.

## Decisions

### D1 — A page may claim the bar's tabs for paths it draws itself

| Option | Tabs stay real links | Kit knows nothing of Dash | Chosen | Why / why not |
|---|---|---|---|---|
| Keep a load per tab; persist the app's state across it | ✅ | ✅ | ❌ | Still a second's reload, and every control would need persisting |
| A Dash-specific hook in the kit | ✅ | ❌ | ❌ | The kit would name a framework one app uses |
| **A cancelable `kit-navigate` event on a tab's click; the page cancels it for its own paths, the bar moves its mark** | ✅ new tab, bookmark, modified click and reload load as before | ✅ any page that can listen | ✅ | One event; the page decides which paths are its own |

`nav.js` dispatches `kit-navigate` (`detail.href`) on a plain left click of a tab. A page
that cancels it shows that path itself, pushing the address; the bar marks the clicked
tab. On back and forward the bar marks again whichever tab it marked at that path in this
document, so it never has to repeat the server's longest-prefix matching (`also`, the
chat tab's project pages) in the browser. Uncancelled, the click is an ordinary link.

What the page shows at a claimed path is still the page's to check: the clinic app
resolves it against the person's grants on the server, as on a load.

### D2 — The cookie holds the theme showing

| Option | System right on server-drawn pages | First visit right | Chosen | Why / why not |
|---|---|---|---|---|
| The cookie holds the choice (0017 D6) | ❌ drawn light | ❌ | ❌ | The faults above |
| `Sec-CH-Prefers-Color-Scheme` client hint | ✅ | ⚠️ | ❌ | Chromium only; the clinic's staff use Safari |
| The kit's pages also draw System as light | ✅ by giving it up | ✅ | ❌ | Takes System from every app for one |
| **`nav.js` writes the theme showing (the choice, else the system's) on every page, and sends `kit-theme` when it differs from what the page was drawn in** | ✅ | ⚠️ one redraw | ✅ | One writer, one meaning; the server reads what the browser shows |

`nav.js` also stamps the theme showing on `<html>` on every page (it no longer removes the
attribute on System and leaves it to the media query), so a page with no media query of its
own, a Dash page, matches its bar. A change of the system's theme while a page is open is
heard (`matchMedia` `change`) and handled like a choice.

A browser that refuses the cookie gets no `kit-theme` from a mismatch: a page that reloads
on it would otherwise reload forever.

## How it works

```mermaid
sequenceDiagram
    participant P as App's page (its own listener)
    participant N as nav.js
    participant S as Server
    S-->>P: page drawn in cookie's theme, bar marked
    N->>N: showing = choice or system's
    alt showing ≠ cookie sent
        N->>N: write cookie
        N-->>P: kit-theme (showing)
        P->>S: reload (clinic) → drawn right
    end
    P->>N: (click a tab)
    N-->>P: kit-navigate (href), cancelable
    alt the page cancels
        P->>P: show the path, push the address
        N->>N: mark the clicked tab
    else not cancelled
        N->>S: the link loads
    end
```

An app's page claims its paths with:

```js
document.addEventListener('kit-navigate', (event) => {
  const path = new URL(event.detail.href).pathname;
  if (!path.startsWith('/dashboards/')) return;
  event.preventDefault();
  // show `path` and push it to the address
});
```

## Consequences

- `nav.chosen_theme()` is now `"light"` or `"dark"` once `nav.js` has run once in a
  browser, `""` only before. A page drawn on the server that cares listens for `kit-theme`.
- A first visit, and the system turning dark on System, cost a server-drawn page one
  redraw (the clinic reloads). The kit's own pages draw in the browser and never need one.
- Tests: `tests/browser/kit/test_nav.py`, a host page drawing two tabs itself (no load,
  back and forward, an unclaimed tab loads) and the theme drawn on the server (System on a
  dark system, a choice from before 0017, a choice in the menu).
