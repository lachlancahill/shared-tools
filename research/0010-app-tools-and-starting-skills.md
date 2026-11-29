# 0010 — An app's own tools and skills, and chats that start with a skill

- Date: 2026-11-29
- Status: accepted, built. First consumer: legal (`HANDOVER.md` 2.1).
- Builds: 0007 Order step 3 ("the tool and skill registration an app with its own domain
  tools needs") and 0007 D1's "the app's tools and skills about its own data".

## Context

Every app but chat has tools about its own data: legal's tutor tools (drills, attempts,
the binder), fitness's coach tools, moving-house's budget tools, the clinic app's
semantic layer. Each kept two copies of each tool: the schema in Python and the words
on the page in a hand-kept JavaScript `TOOLS` table. And two apps need to open a chat for
a purpose: legal's subject picker loads a subject's framework, fitness's Debrief loads the
debrief skill.

## Decisions

### D1 — How an app registers its tools and skills

| Option | Kit's prefix unmoved | One source per tool | Mistakes caught | Chosen | Why / why not |
|---|---|---|---|---|---|
| A call beside `create_app` (`register_tools(...)`) | ✅ | ✅ | ⚠️ order-dependent | ❌ | A second way to configure an app; easy to call after the first request |
| **`AppConfig.app_tools` / `app_skills`, the kit's `ToolSpec` and `Skill`** | ✅ appended after the kit's | ✅ | ✅ at `configure` | ✅ | Everything about an app is in its `AppConfig` already (0007 D8) |

The app's tools are added **after** the kit's in the registry and in both sent lists, so the
kit's tools keep their bytes and order (the cached prefix, chat 0023). A tool with
`skill=None` is sent on every call; one naming a skill is carried by it and called through
`use_skill_tool`, gated exactly as the kit's (chat 0039). Tools run with the kit's
`ToolContext` as their last argument, like the kit's own.

`configure` refuses: a name the kit already has (one name, two meanings), a skill naming a
tool nobody registered, and a tool naming a skill that does not carry it. The kit's own two
registries are held together by its tests; an app's are checked at start, because a
mismatch would otherwise fail on every call.

### D2 — How the page names an app's tool

| Option | Chosen | Why |
|---|---|---|
| Each app ships a JavaScript table (today) | ❌ | Two copies of every tool; a renamed tool draws as "Used a tool" |
| **`ToolSpec.display`: a `Display(icon, now, done, one, many, detail, counted_with)` sent in the page's settings and merged into `tools.js`'s table** | ✅ | The schema and the words sit together; nothing for an app to write in JavaScript |
| Move the kit's own names to Python too | ❌ for now | Two of them (`fetch_url`, `browse`) draw a live line from a function; nothing gained but churn |

`detail` names the argument that says what a call is working on ("bail" for
`{"topic": "bail"}`); without it the kit's generic guess applies. `icon` must be one of the
kit's sprite.

### D3 — A chat that starts with skills loaded

| Option | Legal's subject picker | Fitness's Debrief | Chosen | Why / why not |
|---|---|---|---|---|
| A composer control listing every skill | ⚠️ another menu | ❌ a link, not a choice | ❌ | The purpose is chosen on the app's own page, not in the composer |
| **A link: `/?skill=<name>&q=<words>`; the first message carries `skills`, which the server loads before the first turn** | ✅ | ✅ | ✅ | Any app page can start one; it is a URL, so it works from a link, a button or a form |

The page shows the starting skills as a chip (its `Skill.title`, or the name) that can be
pressed to start without them, and puts `q` in the composer: the person still sends it, so
moving-house's "Research this" (a prefilled message, no skill) is the same link. The server
reads `skills` only for a new chat and only accepts skills that chat could load itself
(its project's groups included); anything else refuses the turn before anything is written.
They are stored on the conversation exactly as a model-side load is, so the first answer's
system prompt already carries their bodies.

## How it works

```mermaid
flowchart LR
  cfg["AppConfig(app_tools, app_skills)"] --> conf["configure: tools.use, skills.use, consistency check"]
  conf --> reg["TOOLS = kit's + app's; SKILLS = kit's + app's"]
  reg --> sent["tools_for: kit's sent tools, then the app's (skill=None)"]
  reg --> page["index: settings.tool_display, settings.skill_titles"]
  page --> js["tools.js merges the app's names"]
  link["/?skill=debrief&q=…"] --> chip["composer chip + draft"] --> post["/api/chat {skills}"] --> conv["create_conversation(skills=…)"]
```

## Consequences

- An app's tools reach the model after the kit's: adding one moves only the app's own
  part of the prefix, once.
- Registration is process-wide, like the model registry: one app per process (as every
  deployment is). Tests that configure another app restore `TEST_CONFIG` afterwards.
- Starting skills are lost on a reload of the new-chat page before sending (the URL is
  rewritten to `/`). Nothing depends on it yet; keep them in the URL if one does.
- Tests: `tests/kit/test_app_tools.py`; the page in `tests/browser/kit/test_startup.py`.
