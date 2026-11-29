# 0016 — What the clinic app needs from the kit

- Date: 2026-11-29
- Status: accepted; D3's `starters` superseded by 0018 (an app's own controls on a new chat)

## Context

The clinic app (`HANDOVER.md`, section 3) is the last chat app to move onto chat-kit and
the largest: SQL over a semantic layer, charts, Excel exports, emails to copy, a
microphone, saved questions, and skills that follow each person's workspace grants. 0007's
test applies to each of these: a part stays in the app only if a *named, present*
difference needs it. Four of them turned out to be features every app gets.

## Decisions

### D1 — Cards an answer places

The clinic app's charts, exports and drafted emails are made by tools, and every tool call
finishes before a word of the answer is written. Appended where they were made, they sat
above the prose that discussed them, in another order (its research 0104). So the model is
handed a reference (`[chart:1]`) and writes it where the card belongs.

| Option | Every app | Model can forge a card | Survives following and reload | Chosen | Why |
|---|---|---|---|---|---|
| The app's own page script redraws the transcript | ❌ | – | ⚠️ its own copy of the follow logic | ❌ | What 0007 removed |
| Server marks (0006 D3) with offsets | ✅ | ❌ | ✅ | ❌ | Offsets into text the model is still writing; the reference is already in the text |
| **A segment carries `ref`; the transcript moves the drawn card to where the prose names it** | ✅ | ❌ a reference to no card draws nothing | ✅ the segment is stored and in the live snapshot | ✅ | One rule in `ui/messages.js`, and the kit's own file cards get it free |

- **Server:** a tool appends its card to `ToolContext.shared` (as `share_file` always has)
  and numbers it with `ToolContext.place(kind)`, which counts per answer and restarts when
  a queued follow-up splits the turn. The turn streams each card as an SSE event named by
  its type; the page sends every such event to one `onSegment` handler.
- **Page:** `AppConfig.page_folder` is served at `/app-static/` with the kit's content
  hashes, and `page_module` names the ES module in it whose `segments` draw the app's own
  types. The kit's `message.js` imports it before drawing anything.
- A card referenced in a paragraph of its own replaces that paragraph's spacing
  (`p.placed`); one referenced inside code is not moved; one never referenced stays where
  it was made.

### D2 — Dictation is the kit's

The clinic app's microphone (its research 0072, 0148) works for any chat: DeepInfra's
Nemotron ASR, the whole recording re-sent every second because the provider has no
streaming route, the button's third state while the last clip is written down.

| Question | Choice | Why |
|---|---|---|
| Where | `transcription.py`, `routes/dictation.py` (`/api/transcribe`), `static/js/voice.js`, a mic in the composer | Every app gets it; no setting |
| When shown | The DeepInfra key is configured and the browser can record | A button that cannot work is worse than none |
| Its cost | Logged per request, not on the usage ledger | A hundredth of a cent spread over a request a second; a row each would outnumber every turn's |

### D3 — Skills a person may load, and chats that start with one

The clinic app's tables follow each person's workspace grants (its 0078, 0079): a table
someone is not granted reads as one that does not exist, and so must the skill that
documents it. Its saved questions (its 0110, 0115) are a skill plus a sentence.

| Question | Option | Chosen | Why |
|---|---|---|---|
| Per-person skills | A tool group per workspace | ❌ | Groups are opted into per project; grants are not the user's choice |
| | **`AppConfig.skill_allowed(user_id, name)`**, asked by the index, `load_skill`, the tool gate and a starting skill | ✅ | One callable; absent means everyone, so other apps are unchanged |
| Saved questions | Kept in the app as its own popover | ❌ | A second composer |
| | **`AppConfig.starters`**: (label, skill, words) buttons on a new chat, shown to those the skill is allowed | ✅ superseded by 0018 | The same mechanism as `/?skill=&q=` (0010 D3), pressed in place |

The clinic app's dropdowns (which person, which month) are not carried over: the words
name what to fill in, and the skill tells the model how to find the last finished month.
**Reversed by 0018** (2026-11-30): left to the model, the person and the period were what
the dropdowns existed to get right.

### D4 — The catalogue and the sandbox

- **GLM 5.3 on Together** joins the kit's models, at the 32,768-token ceiling the clinic
  app sent it on every request since 2026-09 (its 0120), not a guess at more.
- **The sandbox's code** moved from the chat app's `services/sandbox` to
  `services/sandbox` here, with `deploy.sh PROJECT REGION SERVICE CALLER BUCKET EGRESS`.
  `EGRESS=off` is Direct VPC egress for all traffic into a network with no Cloud NAT, which
  the script checks, and Private Google Access for the workspace bucket. The values are an
  app's and this repository is public, so each app's own deploy passes them.

### D5 — Every conversation with a workspace (`code_always`)

The kit keeps an attachment in the conversation's workspace only when the code environment is
on, because otherwise nothing could open it. The clinic app's own tools open them: a workbook
becomes tables `run_sql` joins to the clinic's data, and a document is read by clause.

| Option | Chosen | Why |
|---|---|---|
| A setting that keeps uploads without the code environment | ❌ | The attachment notes would still say "open it with the code environment" to a model without one |
| **`AppConfig.code_always`: every conversation has the code environment, as a project's do, and its toggle is gone** | ✅ | One existing state, used everywhere; the clinic app's sandbox has no egress (D4), so the code its model runs reaches nothing but the workspace |

The cost is the code manual in every prompt and a sandbox cold start the first time code runs.

## How it works

```mermaid
sequenceDiagram
  participant M as Model
  participant T as App tool
  participant K as Kit turn
  participant P as Page
  M->>T: show_chart(sql)
  T->>T: ref = context.place("chart")  (chart:1)
  T->>K: context.shared += {type: chart, ref, figure}
  T-->>M: "Write [chart:1] where it belongs"
  K-->>P: event "chart" (the segment)
  P->>P: app module draws it, kept by ref
  M-->>K: "...as the chart shows:\n\n[chart:1]\n\n..."
  K-->>P: deltas
  P->>P: each draw of the words moves the card to [chart:1]
```

## Consequences

- An app's own card type is one drawer in its page module and one tool appending a
  segment. The card must fit in the message document: the kit's message limits apply.
- `ToolContext.place` numbers per answer, so a reference means "the Nth of these in this
  answer". A model citing a card from an earlier answer gets nothing drawn, which is the
  clinic app's old behaviour.
- `egress off` still reaches Google's APIs, so code could in principle write to a bucket
  somebody else owns. Closing that is VPC Service Controls, which is not built.
- The chat app still deploys its own copy of the sandbox until it moves to this one
  (`HANDOVER.md`, section 4).
