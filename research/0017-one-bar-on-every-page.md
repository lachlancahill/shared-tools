# 0017 — One bar on every page of every app

- Date: 2026-11-30
- Status: accepted, built in chat-kit. Apps move onto it at their next pin, deleting their
  own nav (`HANDOVER.md` 3a A): the clinic app first, then fitness, moving-house, legal, chat.
- Supersedes 0011 D3 (`AppConfig.pages` in the sidebar).
- D2 superseded in part and D6 superseded by 0019 (2026-11-30): a page may claim a tab's
  click for a path it draws itself, and the cookie holds the theme showing, not the choice.

## Context

Every app had two navs that disagreed: its own hand-written bar on its own pages
(fitness's and legal's `base.html`, moving-house's shell, the clinic app's Dash header and
workspace switcher) and `AppConfig.pages` in the kit's sidebar on the chat page. Moving
between the chat and an app's other pages felt like moving between two apps, and the clinic
app's staff found it confusing enough that it was not to be pointed at them until fixed.
Lachlan (2026-11-30): every app may use the kit's nav if it is well designed; the aim is one
app.

What the bar must hold, from what the apps have today:

| App | Tabs | Menu items today | Phone? |
|---|---|---|---|
| chat | none (the chat is the app) | Settings, theme, Admin, Log out | sometimes |
| fitness | Today, History, Progress (+ exercises), Templates, Coach | footer: Feedback, Settings | mostly, dark only |
| moving-house | Overview, Budget, Plan, Assistant, Inventory, Feedback | theme toggle | mostly |
| legal | Chat, Syllabus, Exams, Drills, Binder, Backlog | Settings, Feedback, Admin, Corpus (admin) | sometimes |
| the clinic app | Ask and its workspaces, by grant | theme (server-side, per person) | its staff's own device |

## Decisions

### D1 — One definition

| Option | One place to change | Per-person tabs | Chosen | Why / why not |
|---|---|---|---|---|
| Keep `pages` in the sidebar, each app keeps its own bar | ❌ two | ⚠️ | ❌ | The problem as it stands |
| Each app passes its own bar's HTML to the kit | ❌ five | ✅ | ❌ | Five bars still drift |
| **`AppConfig.nav`: `Tab`s in order, the chat one of them, or a callable of the viewer's id** | ✅ | ✅ the clinic's grants | ✅ | The tabs are data; the kit owns how they look |

`Tab(label, href, also=())`: `also` is other paths the tab owns, because fitness's exercise
pages are Progress's. The tab owning the longest part of the path is marked; `/` owns only
itself; the chat tab also owns the kit's project pages. A fixed tuple must include the chat
(`configure` refuses one that does not); a callable may leave it out, since the clinic app's
people without Ask still have a bar on its dashboards. Tabs carry no icon: the bar is words
(D3), and the sidebar's icon links went with `pages`.

### D2 — Drawn on the server, by one function

| Option | Works on Dash and Jinja pages | No flash or extra request | Per-person | Chosen | Why / why not |
|---|---|---|---|---|---|
| A script that fetches the tabs and draws them | ✅ | ❌ a request per page, the bar pops in | ✅ | ❌ | A second implementation, and a cold start waits on it |
| A web component | ✅ | ❌ | ✅ | ❌ | The same, with more machinery |
| **`chat_kit.nav.bar(path, note)`: markup out, the current tab marked** | ✅ Jinja includes it, Dash calls it from `interpolate_index` (per request) | ✅ | ✅ | ✅ | One function, one template (`kit_nav.html`) |

The kit's pages draw it from `page_base.html` and `index.html`; the factory makes it the
template globals `kit_nav()` and `kit_nav_head()` for every template on the app's server.
The bar reads no database itself. The viewer's id is IAP's header (on an IAP app, even when
the app's own door refuses that person) or the session's id. The person's name, spend and
admin links come from the user already loaded for the page, except on the chat page, which
promises no database read (chat research/0076 D3): there they are drawn empty or hidden
(`data-admin-only`) and filled from the page's bootstrap, as the sidebar's account row was.

### D3 — On a phone: a top bar that scrolls sideways

Both drawn at 390 px over the chat page and fitness's logger
(`tests/browser/kit/test_nav.py` holds the chosen one):

| Option | Six or more tabs (legal, moving-house, the clinic app) | Beside the chat's composer and the keyboard | One layout at every width | Thumb reach | Chosen | Why / why not |
|---|---|---|---|---|---|---|
| Bottom tab bar | ❌ five fit; needs a "More" sheet, a second design | ❌ two bottom bars on the chat page; a fixed bar jumps with the iOS keyboard | ❌ a phone layout and a desktop one | ✅ | ❌ | Lovely for fitness's five, wrong for three of the five apps |
| **Top bar, tabs scrolling sideways, the current one scrolled into view** | ✅ any number | ✅ the bottom stays the composer's | ✅ | ⚠️ a reach up | ✅ | Moving-house already worked this way on phones; the tabs fade at both edges so a cut tab reads as more |

On a phone the app's name gives its room to the tabs (they say where you are); the
menu is under the account button at the right.

### D4 — One menu, the same everywhere

| Option | Chosen | Why |
|---|---|---|
| A `feedback_url` field beside the kit's items | ❌ | Legal also needs Corpus, for its admin only: a second special field |
| **The kit's items, plus `AppConfig.menu`: `MenuLink(label, href, icon, admins_only)`** | ✅ | Feedback is a different page in each app (fitness the kit's suggestions, legal its backlog, moving-house its own); Corpus is legal's |

The menu, in order: the person and their spend (with the usage bar on the chat page),
Settings (for someone the kit admits), the theme (unless `AppConfig.theme` fixes it), the
app's links, Admin (the kit's admin), Log out (password apps). It is a native popover, so
it opens and closes without script.

### D5 — The kit's look on pages that are not the kit's

| Option | Looks the same on a Dash page | An app's CSS cannot break it | Chosen | Why / why not |
|---|---|---|---|---|
| Load the kit's `core.css` on every page | ✅ | ❌ its base rules restyle the app's page, and its `:root` tokens collide with an app's `--ink` | ❌ | |
| **`nav.css`: standalone, everything under `.kit-nav`, its own copies of the kit's tokens as `--kn-*`** | ✅ | ✅ a `div` with `role="navigation"` (no `nav`/`header` for an app's element rules), every rule a class | ✅ | A test holds each copy equal to `core.css` |

Its own two `@font-face` rules, so Chat Sans is there on an app's page too. It sets
`--kit-nav-height` on `:root`, the one name it puts outside itself, so a page can size a
frame under it (the chat page's layout does).

### D6 — The theme, readable by the server

The choice was in `localStorage` only, which a page drawn on the server cannot read; the
clinic app draws its charts in the palette of the theme showing, and kept its own choice
per person for that reason. `nav.js` (the old `theme.js`, now a module with no imports, so
any page can load it) also writes a `theme` cookie, and `nav.chosen_theme()` reads it: the
app's fixed theme, else the cookie, else `""` for the system's. A page drawn in the old
theme hears a `kit-theme` event on the document and redraws; the clinic app reloads, as
its own toggle did.

### D7 — A slot for an app's text

`bar(path, note=...)`: a short text beside the menu. The clinic app's "data as at" date
decides whether any number on its dashboards can be trusted, and it was the Dash header's
other half; under the bar it would be a second header row. Only that page passes one.

## How it works

```mermaid
flowchart LR
    cfg["AppConfig.nav / .menu"] --> bar["nav.bar(path, note)"]
    viewer["viewer: IAP header or session id"] --> bar
    bar --> html["kit_nav.html: name · tabs (current marked) · note · menu"]
    html --> kit["kit pages: page_base.html, index.html"]
    html --> jinja["app's Jinja base: kit_nav()"]
    html --> dash["Dash: interpolate_index"]
    js["nav.js: theme → storage + cookie; current tab in view"] -.-> html
    cookie["theme cookie"] --> chosen["nav.chosen_theme()"] --> dash
```

An app's own page:

```html
<head> … {{ kit_nav_head() }} </head>
<body> {{ kit_nav() }} … </body>
```

A Dash app, in `interpolate_index`: `nav.head()` into the head and `nav.bar(path, note)` at
the top of the body. Its own sub-navigation (the clinic's page tabs and filters) sits under
the bar as a second level.

## Consequences

- An app's tabs are links, so every tab is a URL. The clinic app's workspaces, which were
  buttons switching panels in one Dash page, become paths (`/dashboards/<workspace>/`).
- A callable `nav` runs on every page render: it must be cheap (the clinic's reads grants
  it already caches).
- The sidebar lost the app's name, its page links and the account row; its top row only
  hides it. The settings page, admin and a project's home lost their "back to chat" arrow:
  the chat is a tab.
- Tests: `tests/kit/test_nav.py` (the marked tab, tabs by grant, admin links, the chat
  page's no-read promise, the tokens), `tests/browser/kit/test_nav.py` (a phone).
