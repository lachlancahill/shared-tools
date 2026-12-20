# The jump arrow stayed after closing a fold — 2026-12-20

Chat suggestion `0ce87750`.

## Symptom
While an answer streams, open its reasoning and close it again. The "Jump to latest" arrow
appears on the open and stays, with nothing below the screen to jump to.

## Cause
`ui/transcript.js` showed the arrow whenever the reader was not *following* (`pinned`), and
never asked whether the end was out of sight. Opening a fold stops following, on purpose:
it is intent to read. What was missing is the way back. Following resumes on a scroll
event that reaches the end, and closing a fold in a short answer causes none: the live
turn reserves a screen's height, so the fold opens and closes inside that room, and
neither the scroll position nor the transcript's height changes.

## Fix
| Question | Answer now |
|---|---|
| When does the arrow show? | Streaming, not following, **and** the end out of sight |
| What brings following back? | Reaching the end by any scroll, the arrow, or closing a fold with the end in view |
| When is the arrow reconsidered? | On every scroll, fold press and size change, so text growing past the screen under an open fold brings it up |

"At the end" is one function (`atEnd`), used by all three.

## Implications
Following is the reader's intent and the arrow is a fact about the screen; they were one
variable. An open fold that still fits does not resume following, or the answer growing
past the screen would carry the fold away from the person reading it. Both cases are tested in
`tests/browser/test_chat_ui.py`. WebKit also fails
`test_a_fresh_host_page_restores_native_state_by_address` in most runs, with or without
this change: an existing flake, not looked into.
