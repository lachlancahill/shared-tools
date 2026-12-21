# 0024 — Claude plan access

- Date: 2026-12-22
- Status: accepted. Checked against the real plan, with a `setup-token` token, before release.

## Context

OpenAI calls already try a ChatGPT plan before the API key (0005). Lachlan wanted the same
for Claude. Anthropic's published rules bar products from routing calls through a plan
"unless previously approved" (code.claude.com, legal-and-compliance and Agent SDK overview,
read 2026-12-22). Lachlan confirmed with Anthropic that his apps are not unapproved use
(reported 2026-12-22; Anthropic's exact wording is not recorded here).

## Decisions

### D1 — How a call reaches the plan

| Option | Token goes only to Anthropic's own program | Chosen | Why / why not |
|---|---|---|---|
| **The Agent SDK, running the unmodified Claude Code binary** | ✅ | ✅ | The route Anthropic documents for plan use |
| The Messages API with the plan's token | ❌ | ❌ | Much simpler, and what accounts were blocked for in January 2026 |

### D2 — Who owns the tool loop

Claude Code wants to own the conversation and the tools, and the kit already does.

| Option | Kit's turn loop unchanged | Prompt cache through a tool loop | Chosen | Why / why not |
|---|---|---|---|---|
| Hand Claude Code the whole turn | ❌ | ✅ | ❌ | Budgets, Stop, queued follow-ups and storage would all be rebuilt for one provider |
| A new process for every model call | ✅ | ❌ system and tools only: third call read 6,125 tokens, wrote 3,331 | ❌ | Re-sends all tool output every call. Also needs a made-up "Continue." after results |
| **One process a turn; tool handlers wait for the kit's results** | ✅ | ✅ third call read 8,571, wrote 870 | ✅ | |

### D3 — Where it runs

| Option | Image size of apps without Claude | Moving parts | Chosen | Why / why not |
|---|---|---|---|---|
| **In the app, as the `chat-kit[claude-plan]` extra** | unchanged | none new | ✅ | A turn already lives in one request on one instance, so its process can too |
| In every app | +310 MB | none new | ❌ | Most offer no Claude model |
| A shared service | unchanged | a service, and turns tied to an instance | ❌ | More to run, for one app today |

## How it works

`anthropic_client.stream_completion` asks `claude_plan.Plan.open` first. It returns one
response's events, or raises `PlanUnavailable` before anything is shown, and the API key
answers instead. The user is charged the API's price either way; `plan_cost` records it.

```mermaid
sequenceDiagram
    participant T as Kit's turn loop
    participant P as claude_plan
    participant C as Claude Code (one per turn)
    T->>P: open(history + question)
    P->>C: start: resume history, declare tools
    C-->>T: thinking, text, tool calls
    Note over C: handlers wait
    T->>T: runs the tools itself
    T->>P: open(... + tool results)
    P->>C: handlers return the results
    C-->>T: answer
    P->>C: close, delete its files
```

- **Falls back to the key:** a limit (that model then rests until the plan resets), a refused
  token (ten minutes), more than `MAX_SESSIONS` (4) turns at once, a process that fails to start.
  A turn that moves to the key stays there. A failure after the first words is the turn's error.
- **A follow-up typed mid-turn** starts a new process over the longer history.
- **Every turn ends with `finish_turn`**, which closes a process still waiting for a tool.

## Measured (2026-12-22, SDK 0.2.201, Claude Code 2.1.354)

- Sonnet 5.5 and Opus 5.6 both answer on a Pro plan. First words in 1 to 2 seconds.
- Claude Code adds one sentence to the system prompt ("You are a Claude agent...").
- About 140 MB of memory a process, idle. **1 GiB is tight at four turns; give the app 2 GiB.**
- **`ANTHROPIC_API_KEY` in the environment silently beats the plan.** It is blanked for the process.
- **A tool result over 50,000 characters becomes a 2 kB preview** unless the tool declares
  `maxResultSizeChars`. The class is `ToolAnnotations`. The similarly named `McpToolAnnotations`
  is a different type, accepts the field and drops it.
- After a Stop mid-answer the process can take 5 seconds to go.

## Consequences

- **The transcript format is Claude Code's own and undocumented.** Upgrade the SDK
  deliberately, with a live check of history, parallel tools and a long result.
- **The token comes from `claude setup-token`, lasts a year**, and is the secret
  `CLAUDE_PLAN_TOKEN`. When it lapses the log says the plan refused it and the key pays.
- The API key stays required: an app without one is not offered Claude models.
- Plan calls are under a personal account's terms, not the API's commercial ones. That
  covers whatever users type, so an app holding sensitive data needs its own decision.
- To offer it in an app: depend on `chat-kit[claude-plan]`, add `ANTHROPIC_API_KEY` and
  `CLAUDE_PLAN_TOKEN`, 2 GiB, and the models in `model_ids`.

## Rollout

- **Checked on Cloud Run (2026-12-22)**: chat's deployed image, run as a one-off job under the
  app's own service account at 2 GiB (Python 3.13). Tools and a 50,000-character result were
  right on both models. Five turns at once: four on the plan, the fifth on the key. Nothing
  was left behind. Memory was not measured, only that it was enough.
- **Chat, testing and production (2026-12-22)**: a signed-in Opus 5.6 chat on testing, with about ten
  searches and page reads, was paid for by the plan. Production followed the same day.
