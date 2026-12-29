# Prometeo

Prometeo is a stateful study coach. You give it material you care about — a paper, a book, notes, slides, or another document — and it helps you understand and keep the ideas in that material.

It maps the source into a graph of concepts, teaches one idea at a time in a coaching conversation, then checks retention on later days with a short spaced-repetition quiz. FSRS schedules concepts. The lesson itself can be as long as the idea needs.

Version **0.1.0**. The OpenClaw plugin targets OpenClaw **2026.12.17** or newer.

## What it teaches

The unit of learning is a concept or design idea: why an architecture exists, what problem it solves, what it trades off, and what depends on what. Concrete facts (hardware, hyperparameters, dataset names, line-level APIs) can appear in a lesson to make a principle tangible. The quiz asks whether you can reconstruct the idea, the rationale, and the implications.

A learner can study any document. Topic profiles for discovering and enriching sources are planned as optional extras on top of the learning loop.

## How a study session works

Each source, or each multi-document topic, is its own session. Several sessions can be enrolled. One is focused at a time.

1. **Ingest.** Send a file or URL. Prometeo builds an outline from the document structure and asks which part you want to study.
2. **Scope.** Answer with the whole document, section numbers, a section name, or a description in your own words. Confirm with `yes`. Mapping then runs and can take several minutes.
3. **Learn.** `today` opens today's concept. Prometeo teaches it, answers questions, and can go deeper or draw a diagram. Coaching replies stay ungraded.
4. **Save for tomorrow.** When you are done with the bite, `done` stores the concept for the next day's quiz.
5. **Quiz.** Due concepts from previous days come back as multiple-choice (A–D) and true/false questions. Answers are graded immediately. After the quiz you can take another bite or wrap up for the day.

You can park a session (`pause`), hide it until tomorrow (`snooze`), switch sessions (`use`), or stop programmed learning for a source (`stop`). Cards already in the memory matrix stay.

A morning reminder is sent once per local day when a conversation has something to study. The default morning hour is 08:00, the default timezone is UTC, and the study day rolls over at 04:00.

## How to use it

### Telegram, through OpenClaw

This is the intended day-to-day surface. After [QUICKSTART.md](QUICKSTART.md), talk to the bot in a DM or a group.

You can use slash commands, inline buttons, or ordinary language. The OpenClaw agent routes study intent to Prometeo. Prometeo writes every lesson, quiz question, and feedback message and sends them to the chat.

Each Telegram DM is its own study session. A group shares one session. A forum topic is its own session.

Typical flow:

```text
/prometeo_ingest https://example.com/notes.md
# or attach a file and say you want to study it
whole
yes
/prometeo_today
# ask questions in the chat
/prometeo_done
# answer the quiz with A–D, True/False, or the buttons
/prometeo_wrap
```

### Command line

The `prometeo` CLI is the same learning loop, one process per command. State lives in SQLite.

Without a model backend, ingest and scope still work. Mapping, lessons, and quizzes need `PROMETEO_BACKEND=openclaw-infer` and a running OpenClaw gateway.

```bash
prometeo ingest notes.md
prometeo scope "the chapters on regularization"
prometeo scope yes
prometeo today
prometeo reply "Can you give another example?"
prometeo done
prometeo quiz
prometeo answer A
```

## Commands

Telegram commands and CLI events are the same loop. Buttons in chat map onto these events.

| Action | Telegram | CLI |
|---|---|---|
| List sessions | `/prometeo_sessions` | `prometeo sessions` |
| Start a multi-document topic | `/prometeo_topic Title` | `prometeo topic new "Title"` |
| Ingest a document | `/prometeo_ingest <url>` | `prometeo ingest <path-or-url>` |
| Add a document to the focused topic | `/prometeo_add <url>` | `prometeo add <path-or-url>` |
| List or remove topic sources | `/prometeo_sources`, `/prometeo_remove_source s2` | `prometeo sources`, `prometeo remove-source s2` |
| Choose a focus | `/prometeo_scope …` then `yes` | `prometeo scope "…"` then `prometeo scope yes` |
| Open today's bite | `/prometeo_today` | `prometeo today` |
| Continue the lesson | reply in chat, or `/prometeo_reply` | `prometeo reply "…"` |
| Finish the bite | `/prometeo_done` | `prometeo done` |
| Start a review quiz | `/prometeo_quiz` | `prometeo quiz` |
| Answer the quiz | `A`–`D`, `True`/`False`, or `/prometeo_answer` | `prometeo answer A` |
| Another bite / wrap up | `/prometeo_another`, `/prometeo_wrap` | `prometeo another`, `prometeo wrap` |
| List bites covered so far | `/prometeo_bites` | `prometeo bites` |
| Refresh a past bite | `/prometeo_refresh b2` | `prometeo refresh b2` |
| Check understanding of a bite | `/prometeo_check_my_understanding b2` | `prometeo check b2` |
| Park, snooze, switch, stop, resume | `/prometeo_pause`, `/prometeo_snooze`, `/prometeo_use`, `/prometeo_stop`, `/prometeo_resume` | `prometeo pause`, `snooze`, `use`, `stop`, `resume` |
| Ask for a diagram | ask in chat, or `/prometeo_image` | `prometeo image "…"` |

`/prometeo_stop` asks for confirmation. Send `/prometeo_stop yes` to confirm.

## Sources

Prometeo reads:

- Markdown and plain text, including `http`/`https` URLs (20 MB download cap)
- A JSON bundle with a title and sections
- PDF, EPUB, and DOCX, when a converter command is configured (`PROMETEO_PDF2MD`)

A topic can hold several documents. Cartographer maps each source, then links prerequisite ideas across sources.

## Architecture

Prometeo keeps control flow, scheduling, and grading in Python. The model is used for mapping, teaching, quiz generation, and resolving a focus described in words.

| Piece | Role |
|---|---|
| Ingest | Bytes or a locator become text and an outline. Chapter and slide structure is parsed from the document. |
| Cartographer | Builds a dependency graph of principles from the confirmed sections. |
| Strategist | Prunes concepts already known, orders the route, and picks diagnostic entry points. |
| Daily Bite | Writes the lesson and coaches the conversation. |
| Quiz | Generates a small batch of questions for due concepts. Python grades the answers and updates FSRS. |
| OpenClaw plugin | Owns chat routing, slash commands, buttons, background mapping, and the morning reminder. |

State is per conversation: one SQLite file per chat under `$PROMETEO_HOME/conversations`. Model calls go through `openclaw infer model run`, using the model and credentials already configured in OpenClaw.

Optional diagram generation uses the Gemini image API when a key is configured.

## Install and deploy

See [QUICKSTART.md](QUICKSTART.md) for a from-scratch install: Python package, OpenClaw, Telegram, plugin, and optional converters.

## Repository layout

```text
src/prometeo/          Python learning loop and CLI
openclaw/plugin/       OpenClaw plugin (commands, tools, morning timer)
openclaw/skills/       Agent routing skill
specs/                 Design notes
tests/                 Offline Python tests
```

## Further reading

- [prometeo-overview.md](prometeo-overview.md) — pedagogical contract and kernel architecture
- [specs/skills-3-6-mvp.md](specs/skills-3-6-mvp.md) — learning-loop contract
- [specs/spaced-quiz-framework.md](specs/spaced-quiz-framework.md) — next-day quiz loop
- [specs/openclaw-backend.md](specs/openclaw-backend.md) — OpenClaw backend and conversation store
- [specs/openclaw-agent-handover.md](specs/openclaw-agent-handover.md) — agent tools and routing
