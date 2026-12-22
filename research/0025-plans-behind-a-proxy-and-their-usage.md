# 0025 — Plans behind a proxy, and how much of each is used

- Date: 2026-12-22
- Status: accepted
- Amends 0024 (Claude plan) and 0005 (ChatGPT plan)

## Context

personal-agent picks a model for each new chat by which plan has more to spare
(its research/0112). That needs three things from here: `claude-plan` working for a proxy, which
sees many chats' requests and cannot tell whose is whose; both plans' usage at any hour; and the
reason when a plan refuses, so that somebody can be told.

## Decisions

### D1 — Which process answers a request

A process used to belong to the thread that opened it. A proxy's threads are a pool, so one chat's
question closed another chat's waiting process.

| Option | Two chats at once | Chat-kit unchanged | Chosen | Why / why not |
|---|---|---|---|---|
| Thread owns it | ❌ one ends the other | ✅ | ❌ | The fault |
| The app names the turn, or nobody does | ✅ | ✅ one argument | ✅ | An app knows when its turn ends; a proxy never does |
| The proxy works out the chat | ✅ | ✅ | ❌ | Needs an id every client would have to send |

With no name, a waiting process is only a cache. A new question closes nobody's; it closes by itself
after 15 minutes, or gives up its place when all four are taken. Results that find no process
start one from the history, at the cost of a cold prompt cache. An unnamed process also has to
have seen the same number of messages, or a caller that had shortened its history would be
answered from the long version.

### D2 — Starting from a history that ends in tool results

Claude Code only starts from a question. Tried on the plan (Opus 5.6, `low`):

| What it was asked | Result |
|---|---|
| The results and the new words, in one message | ❌ It did not see the results, and called the tool again |
| The results in the history, the words as the question | ✅ |
| The results in the history, "Continue." as the question | ✅ |

### D3 — How to read a plan's usage

| Option | Spends allowance | Starts a 5-hour window | Chosen |
|---|---|---|---|
| Ask a small model for one word, read the limits beside it | ⚠️ a little | ❌ yes | ❌ |
| Claude Code's `get_usage` control request; Codex's `account/rateLimits/read` | ✅ none | ✅ no | ✅ |

About a second each. Neither is documented, so the parsers raise on a shape they do not know. The new
package, `plan-usage`, holds the readers, the headroom sum and the ranking. **How close to a limit is
too close is each app's own rule**, so it holds no thresholds. `auto-feedback-triage` had its
own copy of the older probes until the evening of 22 Dec.

### D4 — What a refusal says

Both plans now give a `Refusal`: a `kind`, the vendor's words, and when to ask again.

| Kind | Meaning | Needs a person |
|---|---|---|
| `limit` | The allowance is used up | No, it resets |
| `overloaded` | The vendor's servers are struggling | No |
| `problem` | Anything else: a lapsed sign-in, a request the plan will not serve | Probably |

`plan_usage.refusals` keeps a proxy's recent ones, once a session.
Anything unrecognised is a `problem`, so a new kind of failure is reported rather than guessed at.

### D5 — How usage is shown

| Option | One wording everywhere | Chosen | Why / why not |
|---|---|---|---|
| Each app words it | ❌ | ❌ | Two apps had three wordings within a day |
| **`plan_usage.display.usage_text`** | ✅ | ✅ | Plain text and short lines, so any chat can send it. The app gives the plan's name and the timezone |

It compares the week's use with the time gone: use divided by time is the share of "expected", an even spend.

## Checked live (2026-12-22)

Two chats' tool loops through one `Plan`, interleaved on one thread: each got its own answer, and
the second call of each read the first's prompt cache. The same results sent again, with no
process waiting, were answered from the history.
