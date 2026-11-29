# 0011 — What an app with its own corpus and pages needs from the kit

- Date: 2026-11-29
- Status: accepted, built for legal's move (`HANDOVER.md` 2.1). Each item names the real
  difference 0007 asks for before a setting is added. **D3 superseded by 0017** (one bar on
  every page, `AppConfig.nav`).

## Context

Legal is the first app with a corpus of its own (Canada, in process), a student for whom
New Zealand law is always relevant, no sandbox, and a dozen pages beside the chat (syllabus,
drills, exams, binder, readers). 0009 and 0010 gave it sign-in and its tools. Four more
seams were missing.

## Decisions

### D1 — An app's own citation check

| Option | Canada and NZ in one check | Links go to the app's readers | Chosen | Why / why not |
|---|---|---|---|---|
| Legal keeps its own check route | ✅ | ✅ | ❌ | Two checks per answer, and the kit's transcript would still show the NZ-only one |
| An extra pass the kit merges with NZ's | ✅ | ⚠️ | ❌ | The kit would need `legal_corpus.verify` and to know which corpus asked NZ |
| **`AppConfig.check_answers(messages) -> (snapshot, citations per message)` in place of the kit's NZ check** | ✅ the app merges NZ in itself | ✅ the app's own links kept | ✅ | One check, shown the kit's way; the kit's own NZ check gives way only when an app supplies a whole one |

Set, every conversation's answers are checked (in the turn, and again when a conversation
is opened), and the kit keeps each citation's `link`. Unset, nothing changes: NZ-law
conversations get the kit's check with links to its plain-text source route.

### D2 — Tool groups always on

| Option | Chosen | Why |
|---|---|---|
| Legal turns NZ law on per project | ❌ | Legal has no sandbox, so no projects; NZ law could never be on |
| Legal registers its own copies of the NZ tools | ❌ | Seven duplicated tools, the thing 0008 removed |
| **`AppConfig.always_on`: groups every conversation has** | ✅ | The real difference: the tutor's student is NZ-qualified and every subject compares with NZ (legal 0024). The group's skill is in the index; the model loads it when it compares |

`tool_groups.enabled` is the one place it applies, so the tools, the skill index, the gate
and the check all follow. An always-on group must be one the app offers.

### D3 — The app's other pages (superseded by 0017)

`AppConfig.pages`: `(label, url, icon)` links in the sidebar under Search. Every app but chat
has pages that are not the chat (fitness's logger, moving-house's budget, the clinic app's
dashboards), and without a link the chat is a dead end. Icons (here and in tool displays)
are checked against the kit's sprite at start.

### D4 — A family that is off leaves its names free

0010 refused any app tool named like a kit tool. Legal's research skill carries its own
`web_search` and `fetch_url`, which call the web directly; the kit's call the sandbox
(`fetch_url`, `browse`), which legal does not have. Now only the names of kit tools the
app **offers** are refused. The app's tool is registered after the kit's, so dispatch finds
it; the kit's is never sent, because its family is off. The same holds for skills: a kit
skill of a family that is off is left out of the registry, so legal's own `feedback` skill
(its backlog) is the one found.

The skill-tool validator also learned booleans and arrays of records (each record checked
field by field), which legal's marking and drill tools take.

## How it works

```mermaid
flowchart LR
  turn["a turn ends"] --> q{"check_answers set?"}
  q -- yes --> own["app: Canada + NZ, merged; links to its readers"]
  q -- no --> nz{"NZ law on?"} -- yes --> svc["kit: NZ service; links to its source route"]
  own --> seg["citation_check segment"]
  svc --> seg
```

## Consequences

- An app's check runs on every answer, so it must be quick or fail visibly: the kit shows a
  failed check as "unchecked", never as clean.
- `always_on` and `pages` are per app, not per user: an app needing a group for some users
  only still uses `TOOL_GROUP_USERS`.
- Tests: `tests/kit/test_app_tools.py` (the second half).
