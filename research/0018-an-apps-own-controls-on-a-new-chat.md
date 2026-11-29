# 0018 — An app's own controls on a new chat

- Date: 2026-11-30
- Status: accepted, built in chat-kit. The clinic app uses it (its 0210).
- Supersedes 0016 D3's `AppConfig.starters`.

## Context

The clinic app's saved questions (its 0110, 0115, 0150, 0176) are prompts for something its
staff do again and again: a one-on-one pack for one therapist over one finished month, a P&L
review of one month. Before chat-kit they had dropdowns whose choices came from the app's
data (the people still working there, the periods that have finished by the last refresh),
and each conversation was named by those choices. 0016 D3 reduced them to `starters`: a
button that loaded a skill and left "One-on-one pack for " in the box, and the model chose the
person and the period. That is exactly what the dropdowns existed to prevent: a pack about
the wrong person or the wrong month (Lachlan, 2026-11-30).

The controls are the clinic's: its people, its grains, its notion of finished. What the kit
lacked was only somewhere for them to go and a way for them to start the chat.

## Decisions

### D1 — Where the controls live

| Option | Choices from the app's data | Kit knows about templates | Chosen | Why / why not |
|---|---|---|---|---|
| Templates in the kit (fields, choice routes, a panel) | ✅ through a field spec | ❌ yes | ❌ | A form engine for one app's five questions; every grain and rule would become kit config |
| Keep `starters` and let the skill pick | ❌ | ✅ no | ❌ | The wrong-month pack |
| **The page module draws them: `newChat(host, { ask })`** | ✅ from the app's own route | ✅ no | ✅ | The app already ships a module (0016 D1); the kit gives it a slot and one call |

The kit draws an empty `#new-chat-app` under the greeting when the app has a page module,
shown only on a new chat, as the greeting is. If the module exports `newChat`, `app.js`
calls it once with that element. What it draws, how, and from which route is the app's.

### D2 — Starting the chat: `ask({ question, skills, title })`

| Option | The question seen as asked | Named by the app | Chosen | Why / why not |
|---|---|---|---|---|
| Put the words in the box, as starters did | ✅ | ❌ the namer summarises a question that starts the same way every time | ❌ | A sidebar of identical rows (the clinic's 0110) |
| **Send it, with the skills and a `title`** | ✅ it is the first message | ✅ | ✅ | The clinic's old "Ask this" sent too |

`ask` sets the start skills and title and sends the question through the composer, so it is
the same path as a typed message: a press before the settings arrive leaves the question
in the box. The server keeps a non-empty `title` as the conversation's name and never queues
it for naming (`title_prompt` none); an empty one leaves naming as it was. Like `skills`,
`title` is read only for a new conversation.

`starters` is deleted: the clinic app was its only user, and the bootstrap's `skills` list
went with it (it said which starters to show).

## How it works

```mermaid
sequenceDiagram
    participant M as App's page module
    participant K as Kit page (app.js)
    participant S as /api/chat
    K->>M: newChat(#new-chat-app, { ask })
    M->>M: draws controls, choices from the app's own route
    M->>K: ask({ question, skills, title })
    K->>S: { message: question, skills, title }
    S->>S: skills checked as loadable; name = title, no naming queued
    S-->>K: meta { is_new, name }
```

## Consequences

- An app's controls can never load a skill the person may not: the server checks `skills`
  against what the chat could load itself (0010 D3, 0016 D3's `skill_allowed`).
- The kit's namer names from the question only. A question that is the same every day and
  whose answer differs (the clinic's "Today's one thing", its 0155) is better named from the
  answer; that is a kit change nobody has needed enough to make yet.
- Tests: `tests/kit/test_app_tools.py` (a title kept), `tests/browser/kit/test_app_new_chat.py`
  (a module's control starts the chat with its question, skill and title).
