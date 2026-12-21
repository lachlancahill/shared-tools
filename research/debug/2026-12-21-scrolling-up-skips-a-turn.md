# Scrolling up skips to the previous turn — 2026-12-21

## Symptom
Scrolling up through a chat of several turns, the view sometimes leaps from the turn being
read to near the start of the one before it, skipping everything in between. Reported on
lachlancahill-com-chat; the transcript is the kit's, so every app on the kit has it.

Reproduced in Chromium and WebKit with the kit's own modules (the harness in
`tests/browser/conftest.py`): a stored chat of seven answers of 6 to 120 paragraphs, opened
at its end, then scrolled up by 100 px wheel steps while measuring how far the words on
screen moved.

| Engine | Steps to the top | Steps where the words moved more than 100 px |
|---|---|---|
| Chromium, as shipped | 100 | 6, one per turn, 95 to 11,441 px |
| WebKit, as shipped | 100 | the same 6, the same sizes |
| Either, without `content-visibility` | 354 | 0 |

So a reader of that chat is carried past 254 screens' worth of it.

## Cause
Two rules in `ui/chat-ui.css`, each sound alone:

```css
.chat-ui .messages { overflow-anchor: none; }                        /* 0027: anchoring fights following */
.chat-ui .turn:not(:last-child) { content-visibility: auto;
                                  contain-intrinsic-size: auto 700px; } /* 0075 D7: a cheaper sidebar drag */
```

A turn off screen is not laid out and stands as a 700 px placeholder. Scrolling up brings the
turn above into view; the browser lays it out at its real height, and everything below it
moves down by the difference. The scroll position does not change, so the view now shows a
point that much further up the chat: 700 px into the turn above, near its question. Each
jump measured is exactly *real height − 700 px*. The browser's scroll anchoring exists to
correct exactly this, and it is switched off. It would not help in Safari anyway: WebKit
does no scroll anchoring at all, measured with `overflow-anchor: auto`, while Chromium then
corrects every jump.

```mermaid
sequenceDiagram
    participant R as Reader
    participant B as Browser
    R->>B: scroll up 100px, top of turn 6 in view
    B->>B: turn 5 comes into view: placeholder 700px → laid out 12,141px
    Note over B: turn 6 and everything after it move down 11,441px,<br/>scrollTop unchanged (overflow-anchor: none)
    B-->>R: view shows turn 5, 700px below its question
```

Why only "sometimes":

- `auto` in `contain-intrinsic-size` remembers a turn's size once it has been laid out, so a
  turn scrolled past once does not jump again. Scrolling down never jumps: growth below the
  view moves nothing in it.
- Every open of a chat, and every reload after a turn ends (`loadConversation` →
  `clearTurns()`), draws all turns as new elements with nothing remembered, so the jumps
  come back after every answer.
- A turn about 700 px tall barely moves; one shorter moves the view *down* instead.
- WebKit lays a turn out only once its placeholder is 15 to 87 px into the view, so Safari
  shows a blank sliver at the top for a frame before the jump.

Not a cause: the reload's `place()`/`returnTo()` keeps a reader's place exactly (0 px in
both engines), and nothing in `transcript.js` scrolls a reader who is not following.

## Fix
**Removed `content-visibility` from `.turn`** (2026-12-22), the first row below: the only
option with no jumps in either engine, scrolling or after a width change, and it deletes
code rather than adding a mechanism. `transcript.js`'s `holdEnd` comment no longer names a
turn outgrowing its estimate, and the `.messages` rule says why turns must stay laid out.
Regression test: `test_scrolling_up_a_stored_chat_moves_the_words_by_the_scroll`
(`tests/browser/test_chat_ui.py`), seven stored answers of 6 to 120 paragraphs scrolled up
from the end in 300 px steps, asserting the words on screen move by exactly the scroll. It
failed in Chromium and WebKit before the change and passes in both after. Every app pinned
to the commit and deployed: see Rollout.

Options measured:

| Option | Jumps on scrolling up | Jumps after the column narrows (sidebar, panel, resize, rotation) | Cost | Code |
|---|---|---|---|---|
| **Remove `content-visibility` from `.turn`** | 0 | 0 | Re-laying out a 62-turn, 316,000 px chat on a width change: Chromium 0.5 → 11 ms, WebKit 4 → 193 ms; opening it 52 → 94 ms, 114 → 288 ms | Deletes one rule |
| Lay every turn out once after drawing, then let it skip | 0 | 6, 437 to 6,839 px: remembered sizes go stale | The opening cost above, at every draw, and again after every width change to fix the row before | A class toggled over two frames, plus a width watcher |
| Move the view by a turn's growth when the turn is above it (scroll anchoring by hand) | 0 in Chromium; 6 in WebKit as first written | as on the left | Small | Must tell a turn being laid out from a fold opening in a turn the reader is in, and WebKit lays out inside the view; writing back `scrollTop` also stops iOS momentum |
| Turn browser anchoring on while not following | 0 in Chromium | 0 in Chromium | None | WebKit does not anchor, so Safari keeps the bug |

Chosen: remove it. That is 0075's own fallback ("drop `content-visibility` if it misbehaves,
as only Firefox needed it"). The cost is linear in the chat's length and is paid only when
the text column's width changes. The column is capped at 752 px, so dragging the sidebar in
a wide window rewraps nothing. 316,000 px is an extreme chat (about 9,000 lines). Firefox
was not measured here: its Playwright build was not installed.

## Implications
- `content-visibility: auto` is unsafe anywhere the reader scrolls upward through unlaid-out
  content without scroll anchoring. That means every scroller that sets
  `overflow-anchor: none`, and every scroller in Safari.
- The comment in `transcript.js` about "a turn coming on screen and turning out taller than
  its estimate" already knew this happened. It was handled only for a reader at the end.
- The reproduction is the regression test to keep: scroll a stored chat up and assert the
  words move by the scroll and no more.

## Rollout
Every shared-tools package at `2c66156` in every app on the kit, 2026-12-22. Fitness, moving-house
and the clinic app came from `c5329f3`, so they also took 0023, the jump arrow and the NZ law
dates, and llm-catalogue `2ece667`, which that kit needs.

| App | Serving | Back to |
|---|---|---|
| Chat, testing | `lachlancahill-com-chat-testing-00256-n9p` | `-00255-qvw` |
| Chat, production | `lachlancahill-com-chat-00091-pvf` (`-00090-vjx` is CI's build of the same merge) | `-00089-p4t` |
| Legal | `legal-assistant-00034-5gq` | `-00033-gmr` |
| Fitness | `fitness-00026-8xp` | `-00025-fdm` |
| Moving-house | `moving-house-00055-rrl` | `-00054-xkl` |
| The clinic app | `-00176-qsm` | `-00175-54p` |

Checked: chat's served `chat-ui.css` no longer holds the rule, on testing and production.
Fitness's suite was run without its Firestore emulator (no Java on the machine): the 39 tests
that do not need it pass and the app builds. The other apps' suites pass. In WebKit,
`tests/browser/kit/test_nav.py::test_a_fresh_host_page_restores_native_state_by_address`
fails before this change and after it; it is not this change's.
