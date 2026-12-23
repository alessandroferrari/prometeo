# OpenClaw Agent Handover

**Status:** proposal for review. Not an implementation prompt yet.
**Depends on:** `prometeo-overview.md` (§3 intent adapter and scope resolver), `specs/skills-3-6-mvp.md` (runner, skills 3–6), `specs/openclaw-backend.md` (backend, conversation store, deploy).
**Supersedes:** in `specs/openclaw-backend.md`, decisions O1, O6, O7, O10, §7.4, §9.3, and §10. In `specs/skills-3-6-mvp.md`, D15 and D20 as they apply to Telegram, and checks A35 and A38 on Telegram. Everything else in both specs stands.

The OpenClaw main agent becomes the thin language layer the overview calls the intent adapter. It sees the learner’s Prometeo state on every turn, maps what the learner says to runner events through plugin tools, and relays nothing by hand. The runner, the FSM, the skills, FSRS, and the Judge do not change. Skill 5 still writes every lesson, coaching turn, and probe; the agent does not teach.

## 1. Why (test sandbox, 2026-09-24 and 2026-09-25)

Read from `plugin.jsonl`, the conversation database, the agent session transcripts, and the gateway log.

| # | Observed | Cause |
|---|---|---|
| H-F1 | `plugin.jsonl` has 24 lines and no `claim`. Free text never reached Prometeo, including `whole` at 20:18 and 20:51 and a lesson question at 09:48 while `claims` was `reply` | `inbound_claim` fires only for a conversation bound to the plugin. `requestConversationBinding` returns `status: "pending"` with an approval prompt; the plugin drops the result, so the binding is never approved |
| H-F2 | `whole` at 20:18 got `NO_REPLY`; `whole` at 20:51 got “non mi è chiaro cosa intendi con *whole*” | The agent has no idea a scope question is open. Prometeo replies go straight to Telegram and never enter the agent’s session |
| H-F3 | At 20:13 the learner asked “did the cartographer run?”. The agent spent 4 minutes grepping the filesystem, reading the SQLite file and the plugin source | Nothing tells the agent what Prometeo is doing, so it reverse-engineers the state |
| H-F4 | At 09:48, with a bite open, the agent answered “I won’t step into the lesson content… just reply in the chat” | `SKILL.md` forbids the agent to touch Prometeo, and says replies go to Prometeo directly. They don’t (H-F1). The learner has no path that works |
| H-F5 | Every `scope` that mapped hit the 90 s handler limit, answered “Working on it…”, and delivered 19–37 minutes later. The learner sent the scope command twice (09:05, 09:06) | Mapping is 78 sequential `infer` calls. Nothing reports progress, and nothing guards a second submit |
| H-F6 | The opening lesson ends “say “check” and we’ll start the diagnostic”, then the fork line | The bite prompt lets the model name controls. Saying “check” is coaching under D15, and would not reach Prometeo anyway |
| H-F7 | The PDF became one section, `0 Front matter`, 148_482 characters. Scoping was meaningless | The converted markdown has a single heading. §4.1 of the MVP makes all text before the first heading section `0` |
| H-F8 | 37 nodes, 3 edges. The first diagnostic was `cost_effective_post_training_curation`, not the paper’s central idea | Each chunk is mapped alone; edges appear only when a chunk states a dependency on a key it was shown. Descendant count is near zero for every node, so the tie-break picks almost arbitrarily |

H-F1 to H-F5 are the handover problem this spec fixes. H-F6 to H-F8 are pipeline problems found on the way; §11 lists them with the smallest fix for each.

## 2. What “done” means

On the test sandbox, in a Telegram DM, with no slash command:

1. The learner attaches a PDF or sends a URL and says “I want to study this”. The agent ingests it; Prometeo’s outline and scope question arrive in the chat.
2. “Just the RL post-training part” or “the whole thing” scopes it; “yes” confirms. Mapping runs in the background. “How far along is it?” gets a real answer (“41 of 78 chunks”).
3. “Let’s start” opens the bite. A question about the lesson is answered by Skill 5 `coach`, not by the agent and not with a refusal.
4. “Ok, test me” sends the probe. The learner’s next message that answers it is graded, verbatim.
5. “Another one” or “that’s enough for today” runs `another` or `wrap`.
6. “Book a table for two” during an open bite is handled by the agent as usual. The bite stays where it is, and no Prometeo event runs.
7. Every slash command in `openclaw-backend.md` §9.2 still works and gives the same result.

And in every case the agent can say what Prometeo is doing without running a shell command.

## 3. Decisions

| # | Decision | Why |
|---|---|---|
| H1 | The plugin registers agent tools (§5). The agent calls them to send runner events. The agent still never runs the `prometeo` CLI through `exec` | Plugin tools get the conversation from trusted runtime context (`sessionKey`, `deliveryContext`), not from model arguments or from recency. The dispatch problem behind O1 (F5–F6) came from `exec`, not from the agent |
| H2 | The conversation key of a tool call is built from the tool context only, with the rules of `openclaw-backend.md` §5.2. A context from an `explicit:` or `cron:` session, or with no delivery route, is refused | Same guarantee as the command handlers. O2 and O3 stand |
| H3 | The agent picks the event. The runner decides whether that event is allowed in the phase. A refused event changes nothing and returns the phase and the allowed events | This is the overview’s intent adapter: language in, FSM events out. The FSM still owns transitions |
| H4 | Learner text for `reply` and `answer` is the learner’s raw inbound message, captured by the plugin (§6). The agent never supplies or rewrites it. `scope` text may come from the agent | The Judge grades what the learner wrote. Coaching transcripts feed `lesson_overlap`. Scope text is not graded, and the scope resolver already expects paraphrase |
| H5 | `answer` and `reply` are separate tool events. `answer` runs only in `AWAITING_REPLY`, `reply` only in `DISCUSSING` or `SCOPING` | A question the agent misreads as an answer is refused instead of graded. The CLI keeps its single `reply` command; the plugin checks the phase first |
| H6 | The agent may call `test` when the learner asks in words to be checked | Revises D15 on Telegram. `test` sends the probe and grades nothing; grading still needs a separate `answer`. The fork is still the learner’s choice, now stated in words instead of a command |
| H7 | Prometeo’s messages are sent by the plugin, verbatim, split per `openclaw-backend.md` §7.3, to the route captured when the tool was called. The tool result tells the agent what was sent and asks it to answer `NO_REPLY` | The agent does not paraphrase lessons or probes, and long turns keep their fences and buttons. The text is in the tool result, so it is in the agent’s history |
| H8 | Before every agent turn in a conversation that has Prometeo state, the plugin injects a context block (§7) built from the state file. It never starts Python | The agent knows the phase, the concept, and the last turn without asking. Group chatter must not pay for a CLI start (O7’s concern) |
| H9 | Mapping is a background job owned by the plugin (§8). `scope` returns as soon as the job starts. One job per conversation; a second confirm while it runs is refused with its progress | H-F5. A 37-minute call cannot hold a tool call or a handler |
| H10 | `inbound_claim` and `requestConversationBinding` are removed. With no Prometeo turn open, nothing changes for the agent; with one open, the agent routes | H-F1. The binding approval would put an extra “allow” prompt in front of every learner, and still leave the agent blind |
| H11 | `SKILL.md` becomes the agent’s routing contract (§9). It still forbids the agent to teach, grade, write a probe, or answer a probe for the learner | The agent must know how to route, not just what to avoid |

## 4. Conversation identity from a tool context

A tool factory receives `OpenClawPluginToolContext`. The plugin maps it onto the command-context shape `resolveConversation` already reads:

| Command field | From the tool context |
|---|---|
| `channel` | `deliveryContext.channel`, else `messageChannel` |
| `to` | `deliveryContext.to` |
| `accountId` | `deliveryContext.accountId`, else `agentAccountId` |
| `messageThreadId` | `deliveryContext.threadId` |
| `sessionKey` | `sessionKey` |
| `senderId` | `requesterSenderId` |

Then §5.2 of `openclaw-backend.md` applies unchanged: the chat id from `to` and the chat id from the session key must agree, `explicit:` and `cron:` never yield one, and a failure is a refusal with no CLI start. The route is captured at that moment and carried with the job.

The `before_prompt_build` hook (§7) and the `message_received` hook (§6) build the same key from their contexts (`PluginHookAgentContext.channel`, `chatId`, `sessionKey`; `PluginHookMessageContext.channelId`, `conversationId`, `sessionKey`). Which field carries the chat id in each is confirmed on the test sandbox (§13) before implementation.

## 5. Tools

Three tools, registered with `api.registerTool` as a factory, declared in the manifest under `contracts.tools`. They are not optional: a learner who enabled Prometeo should not also have to allowlist its tools.

Every tool resolves the conversation (§4), then enqueues on that conversation’s queue (O8), so a tool call and a slash command from the same chat never race.

### 5.1 `prometeo_status`

No parameters. Reads the state file (§7.1) and returns it as JSON. Starts no process. The agent uses it when the context block is missing or it needs the other sessions.

### 5.2 `prometeo_event`

```json
{
  "event": "scope | today | reply | done | quiz | answer | another | wrap | review | use | pause | snooze | stop | resume | sessions | test | topic_new | sources | remove_source",
  "text": "scope: the learner’s focus in words (or yes, whole, change) · topic_new: the new topic’s title",
  "arg": "review: a concept_key · use / resume: an item_id · remove_source: a source_id (e.g. s2)",
  "confirm": "stop only: true after the learner confirmed in words"
}
```

Rules, checked in the plugin before the CLI starts:

* `reply` and `answer` take no `text`. The plugin uses the captured inbound message (§6). If there is none, the tool refuses with “No learner message to send”.
* `answer` is refused unless the state file’s phase is `QUIZZING`. `reply` is refused in `QUIZZING`. The refusal names the phase and the allowed events. The CLI re-checks the phase under its lock as before.
* `stop` without `confirm: true` returns the warning text of `/prometeo_stop` and runs nothing.
* `remove_source` is refused while a background mapping job is running for the conversation.
* A `scope` confirm that would map starts the background job (§8) instead of waiting.

The event runs as `prometeo --conversation <key> --json <command> …`, exactly as the slash command with the same event. The tool then:

1. sends `messages` to the route with `openclaw message send`, in order, with the phase buttons on the last part (H7);
2. returns:

```json
{
  "ok": true,
  "sent": ["Session: alpamayo r1 · alpamayo_r1 · discussing\n…"],
  "state": { "…": "as §7.1" },
  "refused": null,
  "job": null,
  "reply_with": "NO_REPLY"
}
```

`sent` holds the text that was delivered, cut to 6_000 characters in total, so the agent can discuss it on the next turn. `refused` is `null` or `{"reason", "phase", "allowed"}`; with a refusal nothing is sent, `reply_with` is `null`, and the agent answers the learner in its own words. `job` is set when a background job started or is running (§8).

### 5.3 `prometeo_ingest`

```json
{
  "source": "an https URL, or a local path the agent was given",
  "topic": "optional: 'current' to add to the focused topic, or an existing topic item_id"
}
```

A local path must resolve, after symlinks, inside the OpenClaw media inbound directory or the agent workspace. Anything else is refused. Without `topic`, the plugin runs `ingest <source>` (starting a 1-source topic); with `topic`, it runs `add <source>` (adding `--topic <item_id>` when `topic` is not `"current"`/`"focused"`), then delivers as in §5.2.

A `.pdf` is converted first: the plugin runs `PROMETEO_PDF2MD` (a command template, `{in}` and `{out}` placeholders; unset means PDFs are refused with a message saying so) and ingests the markdown. The outline problem of H-F7 is §11 P2, not this tool’s job.

## 6. Raw inbound capture

A `message_received` handler keeps, per conversation key, the latest inbound message: `messageId`, `content`, `senderId`, `timestamp`. It skips messages that start with `/` and messages whose sender is not authorized. It keeps nothing else. The capture is a `<slug>.inbound.json` file (mode 0600) under `PROMETEO_HOME/conversations`, not process memory: on the test sandbox the hook and the tool did not share memory (2026-09-25 11:34, both `answer` calls refused “No learner message to send”). Each capture writes a `capture` line, with the key and no text, to `plugin.jsonl`.

When `prometeo_event` runs `reply` or `answer`, it takes that message if it is younger than 15 minutes and not yet consumed, marks it consumed, and sends its `content` on stdin. A consumed message cannot be sent twice, so an agent that calls the tool twice in one turn gets a refusal the second time.

In a group, the captured message must come from the sender of the current agent turn (`requesterSenderId`). Another member’s message is never graded as someone else’s answer.

## 7. Context block

### 7.1 The state file

The CLI already writes `<slug>.state.json` after every command (`openclaw-backend.md` §7.4). It grows into the full snapshot the agent needs:

```json
{
  "conversation": "telegram:default:111111111",
  "updated_at": "2026-09-25T09:44:30Z",
  "focus": {
    "item_id": "alpamayo_r1",
    "title": "alpamayo r1",
    "phase": "DISCUSSING",
    "label": "discussing",
    "bite_id": "2adeae05",
    "kind": "diagnostic",
    "concept": {"concept_key": "cost_effective_post_training_curation", "title": "…", "principle": "…"},
    "turns": 1,
    "last_sent": "first 1_500 characters of the last Prometeo turn",
    "probe": null,
    "quiz": null,
    "scope_question": null,
    "sources": [{"source_id": "s1", "title": "alpamayo r1", "sections": 12, "scoped": true}]
  },
  "allowed": ["reply", "done", "today", "pause", "snooze", "stop"],
  "others": [{"item_id": "dl_book", "title": "Deep Learning", "label": "syllabus active", "due": 2, "source_count": 1}],
  "job": null
}
```

* `sources` lists the focused topic’s sources (`source_id`, `title`, `sections`, `scoped`); `others[].source_count` gives the source count on each other topic.
* When `sources` has `0` or `> 1` entries (or during `SCOPING`), `before_prompt_build` includes a `Sources (N): ...` line in `prependContext` so the agent sees which documents are attached and whether any are unscoped.

* `probe` is the probe’s `prompt` in `AWAITING_REPLY`, else `null`. `expected_points` are never written to this file.
* `scope_question` is the outline summary and the question in `SCOPING`, cut to 1_500 characters.
* `allowed` is the runner’s `APPLIES` for the phase, plus `answer` in `AWAITING_REPLY` (H5), minus `reply` there.
* `job` is `{"kind": "map", "item_id", "done", "total", "started_at", "failed": null | "message"}` while a job runs or after it failed. The plugin owns it in a separate `<slug>.job.json`, because the CLI rewrites the state file after every command. `prometeo_status`, tool results, and the hook merge the two files.
* The file is written atomically, as now. `claims` is dropped.

### 7.2 The hook

`before_prompt_build` resolves the conversation from the agent context. With no state file, or a state file with no focus, no others, and no job, it adds nothing. Otherwise it returns `prependContext`, at most 2_500 characters:

```text
[Prometeo] Focused: alpamayo r1 (alpamayo_r1) · discussing · diagnostic bite
Concept: Cost-effective post-training curation — Because RL post-training is computationally expensive, …
Last Prometeo turn (excerpt): Cost-effective post-training data curation asks: where is RL compute …
Allowed now: reply, test, today, pause, snooze, stop
Also enrolled: none. Background job: none.
Route with prometeo_event. Do not teach or answer this concept yourself.
```

It reads one small file and returns. On a read error it adds nothing and logs a `skip` line.

## 8. Background mapping

When a `scope` event (tool or slash command) confirms a set that must be mapped:

1. The plugin runs `scope` with `--defer-map`. The runner confirms and stores the scope exactly as now, does not call Cartographer, and returns the confirmation text plus `"job": {"kind": "map", "item_id", "total": <chunks>}` in the envelope.
2. The plugin delivers that text, writes `job` into the job file (§7.1), and returns to the agent or the command handler at once.
3. It starts `prometeo --conversation <key> --json map <item_id>` outside the conversation queue, so the learner can still ask for status, `pause`, or `sessions` while it runs. Commands that would change that item’s scope, and a second `map`, are refused while the job marker exists.
4. Every `{"progress": …}` line on stderr carries `done` and `total`; the plugin updates the job file. It sends no chat message for progress except one at 50 % when `total` is above 20.
5. On exit, the plugin delivers the mapping message to the route captured at step 1 and clears `job`. On failure it keeps `job.failed` with the runner’s message and delivers that. Confirming the scope again resumes from the cache (MVP §5).

`map <item_id>` is a new CLI command that runs the runner’s existing `_map` for a `SCOPING` item with a confirmed scope. `_map` already runs outside the command transaction and commits each chunk’s cache row, so the job holds no write lock while it calls the model. Before persisting the DAG it re-reads the item under `BEGIN IMMEDIATE` and persists nothing if the phase or the scope changed since the job started (a `stop` during mapping wins; the cache stays). The job limit stays 60 minutes; the job marker is removed on exit, kill, or gateway start. A failed marker stays until the next `scope` event, so the agent can explain the failure.

## 9. `SKILL.md`

Replaces `openclaw-backend.md` §10. It is short and says:

* Prometeo is a study coach with its own state. The `[Prometeo]` block, when present, is the truth about that state. Do not read Prometeo’s files or run `prometeo`.
* How to route, by phase:

| Phase | Learner says | Call |
|---|---|---|
| none | wants to study a document or a link | `prometeo_ingest` |
| any | wants to create a multi-document topic | `prometeo_event topic_new` with the title in `text` |
| any | wants to add another PDF or link to the current (or named) topic | `prometeo_ingest` with `topic: "current"` (or the topic's `item_id`) |
| any | asks what documents are in this topic, or wants to remove one | `prometeo_event sources` / `remove_source` with `source_id` in `arg` |
| none | asks what they are studying | `prometeo_status`, then answer |
| `SCOPING` | which part, or “all of it” | `prometeo_event scope` with their words |
| `SCOPING`, parts listed | yes, go, map it | `prometeo_event scope` with `yes` |
| mapping job running | how far along | answer from the block; call nothing |
| `SYLLABUS_ACTIVE` | let’s study, next | `prometeo_event today` |
| `DISCUSSING` | a question, a challenge, a rephrase, “go deeper” about the concept | `prometeo_event reply` |
| `DISCUSSING` | test me, I’m ready, check me | `prometeo_event test` |
| `AWAITING_REPLY` | an attempt at the probe | `prometeo_event answer` |
| `AWAITING_REPLY` | a hint request or a question | say the check is open and the next answer is graded; offer `pause`. Call nothing |
| `BITE_DONE` | another / enough for today | `another` / `wrap` |
| any | park it, tomorrow, stop this book, switch to X | `pause` / `snooze` / `stop` after asking / `use` |
| any | something unrelated to studying | handle it normally; call nothing |

* After a tool result with `reply_with: "NO_REPLY"`, answer exactly `NO_REPLY`. Prometeo already sent its message.
* Never write, summarize, or complete a lesson, a probe, or a result. Never tell the learner whether an answer is right. Never pass the learner’s words to `answer` or `reply` yourself; the tool takes them from the chat.
* When a tool refuses, tell the learner in one or two sentences what is possible now, from `allowed`.

## 10. Python changes

* `--json` envelope gains `state` (§7.1) and `job` (§8). `claims` is dropped.
* The state file is the §7.1 snapshot, written by `_finish` and by `morning --all`. `status` prints it.
* `scope --defer-map` and `map <item_id>` (§8). Progress lines carry `done` and `total`.
* `runner.state_snapshot()` builds §7.1 from the store without taking the write lock. It never reads `expected_points`.
* The `text` command stays for local use; the plugin no longer calls it.

## 11. Pipeline fixes found on the way

Each is small and independent of the handover. They are in scope because each one made the test session worse.

| # | Fix | Check |
|---|---|---|
| P1 | `bite.md`: never name a control, a command, or a keyword to type (“say check”, “/prometeo_test”). The runner’s fork line is the only control text. The validator rejects `open`/`coach` messages that contain `/prometeo_` | H-F6. A test with a stub output containing `/prometeo_test` is rejected and retried |
| P2 | Ingest: when the outline has one section longer than 30_000 characters, split it on lines that look like numbered headings (`^\d+(\.\d+)*\.?\s+[A-Z]` on a line of at most 80 characters, outside fences), with the same id rules as ATX headings. If that finds fewer than 3, keep one section and say in the scope question that the document has no outline, how many mapping calls “whole” costs, and that a focus can be described in words | H-F7. A fixture of the converted Alpamayo-R1 markdown yields its numbered sections |
| P3 | Scope question: always state the Cartographer call count and an estimated time from the median of `model_calls.elapsed_ms` for `cartographer` in that database (default 30 s) | H-F5. The learner knows “whole” is 40 minutes before saying yes |
| P4 | Diagnostic queue: when the merged DAG has fewer edges than a quarter of its nodes, rank candidates by first-span `order` instead of descendant count | H-F8. The first bite of a flat DAG is the source’s first idea, not an arbitrary one |

A better edge pass (a Cartographer call over the merged key list only) is an open point, not part of this spec.

## 12. Acceptance checks

Unit tests run offline, as in `openclaw-backend.md` §12: `node --test` with fake contexts and a fake `prometeo`, and pytest for the CLI.

| # | Given | Expect |
|---|---|---|
| C1 | A tool context with `sessionKey agent:main:telegram:direct:42` and `deliveryContext {channel: telegram, to: telegram:42}` | Key `telegram:default:42`; route target `42` |
| C2 | A tool context whose `deliveryContext.to` and session key disagree, or an `explicit:` session with no `deliveryContext` | Refused, logged, CLI not started |
| C3 | `prometeo_event answer` while the state file says `DISCUSSING` | Refused with `phase` and `allowed`; CLI not started; nothing sent |
| C4 | `prometeo_event reply` with a captured inbound message | CLI `reply -` with that message’s content on stdin; the message is marked consumed |
| C5 | A second `reply` in the same turn | Refused “No learner message to send” |
| C6 | `answer` in a group where the captured message is from another member | Refused; CLI not started |
| C7 | Any event that sends messages | Messages go to the route captured at the call; the result has `sent`, `state`, `reply_with: "NO_REPLY"` |
| C8 | `before_prompt_build` in a conversation with a focused `AWAITING_REPLY` item | The block has the probe prompt, `answer` in allowed, and no expected point text |
| C9 | `before_prompt_build` in a conversation with no state file | Returns nothing; Python not started |
| C10 | `scope yes` that must map | Returns within 5 s with `job`; `map` runs in the background; progress updates the state file; the mapping message reaches the captured route when it ends |
| C11 | A second `scope yes` while the job runs | Refused with the job’s progress; no second `map` |
| C11b | `stop` while the job runs, then the job finishes | The item stays `STOPPED`; no DAG is persisted; chunk cache rows remain |
| C12 | `stop` without `confirm` | The warning is returned; nothing runs |
| C13 | `prometeo_ingest` with a path outside the media and workspace directories | Refused |
| C14 | The CLI envelope after `test` | `state.focus.probe` is the prompt; no `expected_points` anywhere in `state` or the state file |
| C15 | Every §9.2 slash command | Same CLI call and same delivery as before |
| C16 | P1 to P4 | As in §11 |

On the test sandbox, by hand, in a DM with no slash command: the §2 script, once end to end, plus:

| # | Given | Expect |
|---|---|---|
| C30 | The 09:48 question from H-F4, during `DISCUSSING` | Skill 5 `coach` answers it; one `model_calls` row for `bite`/`coach` |
| C31 | “Is the mapping done?” during a job | The agent answers with `done`/`total`, with no `exec` in the transcript |
| C32 | An unrelated request during an open bite | The agent handles it; no Prometeo event in `plugin.jsonl`; the bite is unchanged |
| C33 | “Test me”, then a real answer | One probe, then one `reviews` row whose `reply` is the learner’s message byte for byte |

## 13. Confirmed on the test sandbox (2026-09-25, OpenClaw `2026.7.1-2`, from the installed code and config)

* **Tool context.** Core builds `deliveryContext` from the run’s `agentChannel`, `agentTo` (the inbound `OriginatingTo`/`To`), `agentAccountId`, `agentThreadId`. A DM session delivers to `{channel: "telegram", to: "telegram:<chat id>", accountId: "default"}` and a group to `{channel: "telegram", to: "telegram:-<group id>", accountId: "default"}`, the same `to` shape as the command context. `sessionKey` is `agent:main:telegram:(direct|group):<id>`. The factory runs per agent run, so the context is that run’s.
* **Exposure.** The test sandbox has `tools.profile: "coding"`, which does not include `group:plugins`. Deploy appends `prometeo` (the plugin id) to `tools.alsoAllow`.
* **`message_received`.** Dispatched fire-and-forget before the agent run. The context carries `channelId` (`telegram`), `conversationId` (`telegram:<chat id>`, from `OriginatingTo`), `accountId`, `sessionKey`, `senderId`; the event carries `content`, `messageId`, `senderId`, `threadId`, `timestamp`. The agent calls a tool only after at least one model round trip, so the capture is in place by then; the tool refuses when it is not.
* **`NO_REPLY`.** The exact token is filtered from outgoing payloads (`concepts/agent-loop.md`); the 20:18 turn confirms it sends nothing.
* **`prependContext`.** The runtime separates hook context from the user prompt and keeps it as hidden runtime context, not as persisted user text. Hook handlers have a 15 s default budget. To recheck by hand in the session transcript after deploy.
* **OpenClaw `2026.12.17` updates (2026-12-23).**
  * `before_prompt_build` requires declaring `contracts.conversationAccess: ["read"]` in `openclaw.plugin.json` and approving capabilities (or setting `plugins.entries.prometeo.hooks.allowConversationAccess: true`).
  * Telegram inline buttons use `action: { type: "callback", value: "prometeo:<event>[:<arg>]" }` handled by `api.registerInteractiveHandler({ channel: "telegram", namespace: "prometeo", ... })` (since `action: { type: "command" }` routes through `tgcmd:` and is stamped `non-plugin` in `bot-message`, falling through to the LLM).
  * Outbound sends use `api.runtime.channel.outbound.loadAdapter(channel).sendPayload(...)` in-process, falling back to `openclaw message send` CLI if unavailable.
  * `openclaw infer model run` defaults to `--gateway` because `--local` is blocked while the gateway owns SQLite state.

## 14. Build order

1. §13 checks with a logging-only tool and hooks. Write the answers into §4 and §6.
2. Python: state snapshot, envelope, `--defer-map`, `map`, P1–P4, with C14 and C16.
3. Plugin: tool context resolution, the three tools, inbound capture, context hook, background jobs; remove `inbound_claim`, `requestConversationBinding`, and `lib/claim.js`. C1–C13, C15.
4. `SKILL.md` (§9).
5. Deploy with the local deploy script (`openclaw-backend.md` §11), then C30–C33.
