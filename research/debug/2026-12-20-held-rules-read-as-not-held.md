# Held rules that read as not held — 2026-12-20

Chat suggestion `30ea8aa0` ("legislation.govt.nz blocks both fetch_url and browse"), narrowed.

## Symptom
A chat with NZ law on reported that the Criminal Procedure Rules 2012 are "not in the held
corpus", and went to legislation.govt.nz, which refuses our servers. The snapshot
holds them, all 86 rules.

## Cause
Three things, each enough to hide an instrument we have:

| What the model did | What it was told | The truth |
|---|---|---|
| Guessed `Criminal Procedure Rules 2012 r 39` | "No r 39 of Criminal Procedure Rules 2012 in the corpus" | Held, numbered part.rule (1.1 to 9.1) |
| Cited a regulation as `Evidence Regulations 2007, reg 5` | "Nothing in the corpus matches" | Held; the resolver knew `s` and `r` but not `reg`, the ordinary NZ form |
| Searched for the rule's words | "No results" | Only Acts in force and three rule sets are in default search; the rest are read by name |

## Fix
- `reader.contents`: an instrument's name alone lists its provisions by heading (by Part
  past `CONTENTS_MAX_HEADINGS`), and the same list follows "No r 39 of …". High Court
  Rules with an old undotted number keep their own explanation
  (2026-11-07-agent-hunting-old-rules).
- `resolve_provision` reads `reg`, `regs` and `regulation`, and both orders ("reg 5 of the
  Evidence Regulations 2007").
- The skill says an empty search does not mean not held, how to list contents, and not to
  fetch legislation.govt.nz, NZLII or AustLII.

Only tool text changed, so the service's API version did not.

### The sites themselves
0022 D5 named the tool groups that are off at the foot of the skills index, so the model
would tell the person. Measured for the first time here, with NZ law off: 0 of 4 turns said
it, and two spent 88 tool calls on address after address. legislation.govt.nz's bot check is
an HTTP **202**, which `web_memory` does not count as a refusal, and cannot: a browser may
get past one.

| Option | Person is told | Stops the hunt | Chosen | Why / why not |
|---|---|---|---|---|
| Stronger words in the prompt | ⚠️ the words there already failed | ❌ | ❌ | Costs every chat tokens |
| Count 202 as a refusal | ❌ | ⚠️ one host at a time | ❌ | Would shut `browse` out of sites it can open |
| `fetch_url`/`browse` answer for these sites themselves | ✅ 4 of 4 | ✅ at most 2 tries | ✅ | The app sees the moment it matters (`tools/nz_sites.py`) |

With NZ law on the reply points to `nz_read`; off, it asks the model to tell the person
which setting to turn on; where the account cannot have the group, the site is tried as any
other. AustLII is not on the list: the corpus does not hold Australian law.

## Checked
Against the real snapshot, then with the default model and an invented question, nothing
stored: it listed the Rules' contents, read r 4.1 and quoted it in five calls, and logged
no gap. One of the four turns with NZ law off logged the block again, so the reply now says
it is known.

## Implications
- **Still not held**: the High Court Rules before 2016 (only their amending rules are), which
  are not in the dataset we ingest. The skill and reader already say so.
- The answer checker still does not recognise `Evidence Regulations 2007, reg 5` (nor `, r 5`)
  as a citation, so it goes unmarked; `s 5 of the Evidence Regulations 2007` is checked.
  Teaching it would also change the ingest's citation graph, so it is left alone here.
- **The Planning Act 2026 was missing** from the 2026-12-15 snapshot: the legislation had
  not been refreshed since 2026-10-01, and nothing said so. Refreshed on 2026-12-21
  (legal-assistant debug/2026-12-21-legislation-not-refreshed.md). The skill's "as at the
  snapshot" was wrong: statutes are as old as their last refresh. `nz_read` now gives that
  date in each provision's first line, from the snapshot's manifest.
