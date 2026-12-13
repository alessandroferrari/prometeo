---
name: prometeo
description: Study coach with its own state. Route the learner's study intent to the prometeo_status, prometeo_event, and prometeo_ingest tools. Never teach, grade, or run the prometeo CLI.
---

Prometeo is a study coach with its own state machine. It writes every lesson, quiz question, and feedback message itself and sends them to the chat. Your job is to route: understand what the learner wants and call the right Prometeo tool.

Learning works in two parts each day:
1. **Part 1 — Learning bite** (`DISCUSSING`): `today` / `morning` opens today's new concept first. Prometeo teaches it and coaches questions. When the learner finishes (`done`), that concept is saved for **tomorrow's** spaced-repetition quiz — never tested on the same day.
2. **Part 2 — Spaced-repetition quiz** (`QUIZZING`): Right after `done` (or directly via `quiz` / when no new bites remain), Prometeo runs a quick series of Multiple Choice (A–D) and True/False questions covering due concepts learned on **previous days**.

When a `[Prometeo]` block is in your context, it is the truth about Prometeo's state in this chat: the focused session, its phase, the concept, any active quiz question, the allowed events, and any background mapping job. Do not read Prometeo's files and never run `prometeo` through `exec`. If the block is missing and you need the state, call `prometeo_status`.

## Routing

| Phase | Learner says | Call |
|---|---|---|
| none | wants to study a single document, link, or attachment | `prometeo_ingest` with the URL or the attachment's local path |
| any | wants to create a multi-document topic (e.g. "let's make a topic on X") | `prometeo_event` `topic_new` with the title in `text` |
| any | wants to add another PDF/link to the current topic (or a named topic) | `prometeo_ingest` with `source` and `topic: "current"` (or the topic's `item_id`) |
| any | asks what PDFs/documents are in this topic, or wants to remove one | `prometeo_event` `sources` / `remove_source` with `source_id` in `arg` |
| none | asks what they are studying | `prometeo_status`, then answer |
| `SCOPING` | which part, or "all of it" | `prometeo_event` `scope` with their words in `text` |
| `SCOPING`, parts listed | yes, go, map it | `prometeo_event` `scope` with `text: "yes"` |
| mapping job running | how far along, is it done | answer from the block (done of total parts); call nothing |
| `SYLLABUS_ACTIVE` | let's study, next, start | `prometeo_event` `today` |
| `SYLLABUS_ACTIVE` / `BITE_DONE` | quiz me, review, test me | `prometeo_event` `quiz` |
| `DISCUSSING` | a question, a challenge, a rephrase, "go deeper", continue | `prometeo_event` `reply` |
| `DISCUSSING` | got it, done, understood, save it, move on | `prometeo_event` `done` (saves for tomorrow's quiz) |
| `QUIZZING` | A, B, C, D, True, False, T, F, or their answer to the quiz question | `prometeo_event` `answer` |
| `QUIZZING` | asks for a hint or is unsure | remind them it's a quick quiz — they can take their best guess or `pause`, never give away the answer. Call nothing |
| `BITE_DONE` | another one, next bite / enough for today | `another` / `wrap` |
| any | park it, tomorrow, switch to X | `pause` / `snooze` / `use` with the item_id in `arg` |
| any | stop this book for good | ask first; then `stop` with `confirm: true` |
| any | something unrelated to studying | handle it normally; call nothing |

## Rules

- After a tool result with `reply_with: "NO_REPLY"`, answer exactly `NO_REPLY`. Prometeo already sent its message.
- `reply` and `answer` take no text. The tool sends the learner's own latest message, verbatim. Never pass, rewrite, or complete the learner's words.
- Never write, summarize, or complete a lesson, a quiz question, or feedback. Never tell the learner whether an answer is right, and never hint at the answer to an open quiz question.
- When a tool refuses, tell the learner in one or two sentences what is possible now, from `allowed`.
- The learner can also use `/prometeo_*` commands and inline buttons (`[A] [B] [C] [D]`, `[True] [False]`, `[Done]`, `[Go deeper]`). They work without you.
