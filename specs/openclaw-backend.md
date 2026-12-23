# OpenClaw Backend and Adapter

**Status:** proposal for review. Not an implementation prompt yet.
**Depends on:** `specs/skills-3-6-mvp.md` (runner, skills 3–6, §9 commands, §14 Telegram notes), `notes/handover.md` (what is built).
**Scope:** run the existing learning loop on an OpenClaw sandbox (the test sandbox), reached from Telegram DMs and groups. Nothing here depends on any other project installed on the same sandbox.

The runner, the FSM, the skills’ schemas, and the FSRS write path do not change. This spec adds four things around them: a model backend that runs through OpenClaw, the skill prompts, a conversation-scoped store, and an OpenClaw plugin that owns every inbound and outbound Prometeo message.

## 1. What “done” means

On the test sandbox, from Telegram:

1. In a DM, `/prometeo_ingest <url>` on a markdown source shows the outline and asks for a focus. A focus answer and `yes` map it. `/prometeo_today` opens a bite; free text coaches; `/prometeo_test` sends the probe; the next free text is judged; the end-of-bite question follows.
2. In a group, the same flow runs against that group’s own state. A DM and a group used at the same time never read each other’s state and never receive each other’s messages.
3. Every Prometeo reply lands in the chat (and forum topic) that sent the event. No reply is ever routed by “most recent chat”.
4. With no open lesson in a chat, free text in that chat goes to the OpenClaw agent as before.
5. The morning reminder reaches each chat that has something to offer, once per local day.
6. The model calls use the model and credentials already configured in OpenClaw (DeepSeek today), without an agent turn, tools, or session history.

## 2. Out of this spec

* Any sandbox other than the one the local deploy script targets (§11).
* Grokbot and the Cursor Pro backend. The backend port in §6 is where it plugs in later.
* PDF ingest. Phase 1 ingests markdown, plain text, and the JSON bundle (§4.1 of the MVP spec). PDF with TOC-based outlines is a separate ingest adapter (§13, phase 2).
* Inline buttons. Phase 1 uses the text commands in §9.2. The JSON contract (§7.3) already carries the buttons so phase 2 only touches the plugin.
* Radar, Enricher, profiles, and the intent adapter, as in the MVP.

## 3. Findings on the test sandbox (2026-09-24)

These were checked read-only on the sandbox. They are the constraints the design is built on.

| # | Finding | Consequence |
|---|---|---|
| F1 | OpenClaw `2026.7.1-2` in a container, workspace `~/.openclaw/workspace`, Python 3.14.4, Node 24. `fsrs` is not installed | Prometeo gets its own venv. `fsrs==6.3.2` on 3.14 must be checked at deploy |
| F2 | `openclaw infer model run --local --json --prompt <text>` runs a lean one-shot completion on the configured provider (`deepseek/deepseek-flash`). No agent turn, no tools, no transcript. Reply text is at `outputs[0].text`; logs go to stderr | This is the model backend (§6) |
| F3 | `infer model run` has no system-prompt flag, no temperature flag, and no prompt-file or stdin option. Flags: `--prompt`, `--model`, `--thinking`, `--local`, `--gateway`, `--json`, `--file` (images only) | Instructions and payload go in one `--prompt` argument, bounded by Linux’s 128 KiB single-argument limit. The Judge stays at one sample |
| F4 | One `infer` call took 10.5 s wall time; the provider call inside it took 0.6 s | Every skill call costs about 10 s of CLI start-up. A 30-chunk map adds about 5 minutes. `--gateway` transport is measured before release (§6.4) |
| F5 | Exec hooks never receive a channel context. In chat sessions, an exec’s origin is only visible as a prefixed `channelId` and the session key `agent:main:telegram:(direct\|group):<id>` | An exec-based skill can only learn its chat indirectly |
| F6 | Execs also run in `agent:main:explicit:<uuid>` and `agent:main:cron:…` sessions. Those sessions have no `spawnedBy`, `route`, or `deliveryContext` in `sessions.json` | An exec there cannot find its parent chat except by guessing from recency. This is the dispatch bug to avoid |
| F7 | The plugin SDK has `api.registerCommand` (runs before the agent, bypasses the LLM; context carries `channel`, `channelId`, `from`, `to`, `accountId`, `messageThreadId`, `threadParentId`, `sessionKey`, `senderId`) and an `inbound_claim` hook (claim an inbound message before agent routing) | Prometeo is driven by a plugin, not by the agent running a CLI |
| F8 | `openclaw message send` supports `--channel`, `--target`, `--account`, `--thread-id`, `--reply-to`, `--presentation <json>` (buttons), `--json` | Unprompted messages (morning) and phase-2 buttons use it with an explicit, stored route |
| F9 | Skills load from `skills.load.extraDirs`; plugins from `plugins.load.paths` with a per-plugin `enabled` flag | Deploy appends Prometeo’s dirs to both lists |

## 4. Decisions

| # | Decision | Why |
|---|---|---|
| O1 | The OpenClaw agent never runs `prometeo`. A Prometeo OpenClaw plugin receives every Prometeo event at ingress (commands and claimed free text) and runs the CLI itself. | F5–F6. An agent exec can land in a session that has lost its chat. A plugin handler is called with the chat of the message it is handling, so there is nothing to recover. |
| O2 | The destination of every reply is the conversation of the event that caused it, captured once at ingress and carried with the job. It is never recomputed later, never taken from `senderId` in a group, and never inferred from which chat was active last. | This is the whole dispatch fix. Recency is what mixes a DM with a group when both are active. |
| O3 | No resolvable conversation means no action: the plugin answers “Prometeo can’t tell which chat this came from, so nothing was done” when it can, and logs otherwise. There is no fallback. | A wrong chat is worse than no reply. |
| O4 | State is per conversation: one SQLite file per conversation key (§5). A group is one shared study session; each DM is its own. The global competency matrix is per conversation too. | The learner chose per-chat state. It also makes cross-chat interference impossible by construction: a command can only open its own file. |
| O5 | The model backend is `openclaw infer model run`, one subprocess per skill call, with a fresh prompt and no session. It never uses `openclaw agent`, a session key, or `--deliver`. | F2. Same model and credentials as OpenClaw, no chat context leaking into Cartographer or the Judge, no chance of a model call posting to a chat. |
| O6 | Free text is claimed only when the conversation has an open Prometeo turn (`free_text_event()` is `scope` or `reply`). In a group, a message is claimed only if it replies to a Prometeo message. In a DM, any non-command text is claimed. | D20 of the MVP spec, and a group’s unrelated chatter must not be graded. |
| O7 | The plugin reads a small per-conversation state file to decide claims. It does not start Python for messages it will not claim. | Group traffic must not pay 10 s per message. |
| O8 | Within one conversation, jobs run one at a time in arrival order (a per-conversation queue in the plugin). Different conversations run in parallel. SQLite `BEGIN IMMEDIATE` stays as the backstop, and `bite_id` still drops stale events. | Two messages sent quickly in one chat must not race; two chats must not wait on each other. |
| O9 | Unprompted messages (the morning reminder, the result of a job that outlived its handler) are sent with `openclaw message send` to the route stored in that conversation’s database, never to a route looked up at send time. | Same principle as O2 for messages with no inbound event. |
| O10 | Prometeo’s `SKILL.md` is informational. It tells the agent what Prometeo is, which commands exist, and that the agent must not run `prometeo`, send lesson text, or answer on Prometeo’s behalf. | The agent can still point users at `/prometeo_*`, without becoming a second dispatch path. |
| O11 | Prometeo reads no environment variable set by another project, and ships its own plugin. Every variable it reads starts with `PROMETEO_`. | The design must hold on a sandbox where Prometeo is the only thing installed. |

## 5. Conversation identity

### 5.1 The key

```text
<channel>:<account>:<chat_id>[:t<thread_id>]
```

* `channel` is the OpenClaw channel id (`telegram`).
* `account` is `accountId`, or `default` when OpenClaw gives none.
* `chat_id` is the chat, not the sender. In a Telegram DM they are equal; in a group they are not.
* `:t<thread_id>` is present only for a forum topic (`messageThreadId`). Two topics of the same group are two conversations.

Examples: `telegram:default:123456789`, `telegram:default:-1001234567890`, `telegram:default:-1001234567890:t42`.

The database file is `$PROMETEO_HOME/conversations/<slug>.sqlite`, where `slug` is the key with every character outside `[A-Za-z0-9_-]` replaced by `_`, plus the first 8 hex characters of the key’s SHA-256 so two keys cannot collide after slugging. `PROMETEO_HOME` defaults to `$OPENCLAW_STATE_DIR/prometeo`, then `~/.openclaw/prometeo`.

### 5.2 Resolution in the plugin

The plugin builds the key from the handler context only, in this order, and stops at the first rule that yields a chat id:

1. The explicit chat field of the context. Which of `to`, `from`, and `channelId` carries the chat for Telegram DMs, groups, and topics is confirmed on the test sandbox before implementation (§14); the rule is written against that result, not guessed.
2. The session key, when it has the shape `…:<channel>:(direct|group|channel):<id>`.

Then:

* If both rules yield an id and they differ, the event is refused (O3) and logged. A disagreement means one of them is wrong and there is no way to know which.
* `senderId` is never a chat id, except when the session key says `direct` and `senderId` equals the id from rule 2.
* A session key of shape `explicit:…` or `cron:…` never yields an id.
* The thread id comes from `messageThreadId` only.

### 5.3 The stored route

The first event in a conversation writes its route into that database’s `settings` row: `route_channel`, `route_account`, `route_target` (the chat id), `route_thread`. Later events check that their key matches the file they opened (it always does, since the file is chosen by key) and refresh nothing. O9 sends use this route.

## 6. Model backend

### 6.1 The port

`skills.LLM` stays `(skill, payload, temperature) -> dict`. The CLI chooses the implementation from `PROMETEO_BACKEND`:

| Value | Implementation |
|---|---|
| unset | The current stub that raises `No model backend is configured` (tests keep injecting their own) |
| `openclaw-infer` | §6.2 |

A backend also declares `supports_temperature`. The CLI refuses to start when `judge_samples > 1` and the backend does not support temperature, with a message naming the setting.

### 6.2 `openclaw-infer`

New module `src/prometeo/backends/openclaw_infer.py`.

Command, run with `subprocess.run`, no shell, `stdin` closed:

```text
<PROMETEO_OPENCLAW_BIN or "openclaw"> infer model run --gateway --json --prompt <prompt> [--model <PROMETEO_MODEL>] [--thinking <PROMETEO_THINKING>]
```

`--gateway` is the default (required on OpenClaw `2026.11.8+` / `2026.12.17`, where `--local` is rejected while the gateway owns SQLite state). It switches to `--local` when `PROMETEO_INFER_TRANSPORT=local`.

Prompt assembly, one string:

```text
<contents of prompts/<skill>.md>

## Output
Return exactly one JSON object and nothing else. No prose before or after it, no code fence.

## Input
<json.dumps(payload, ensure_ascii=False, indent=2)>
```

`call_skill` already adds `validation_error` to the payload on the retry, so the prompt tells the model to fix that error when the field is present.

Rules:

* If the UTF-8 prompt exceeds 120_000 bytes, raise before the call. The error names the skill and the size. (Cartographer is bounded by the 6_000-character chunk and the 50-key vocabulary, so this is a guard, not a normal path.)
* Timeout `PROMETEO_MODEL_TIMEOUT_S`, default 300. A timeout raises.
* A non-zero exit, an unparseable stdout, `ok` not `true`, or an empty `outputs[0].text` raises with the first 500 characters of stderr.
* Stdout is parsed as one JSON document. If that fails, the parser takes the text from the first line that starts with `{` to the end.
* The reply text is stripped of one surrounding code fence if present, then parsed with `json.loads`. It must be an object.
* Temperature is ignored. `supports_temperature = False`.
* Every exception propagates to `call_skill`, which retries once and then raises `SkillFailure`, so the runner’s “no state change on failure” rules (§9 of the MVP spec) apply unchanged.

### 6.3 Call log

A new table `model_calls` in each conversation database: `at`, `skill`, `turn` (for bites), `backend`, `provider`, `model`, `prompt_bytes`, `elapsed_ms`, `ok`, `error`. It is written outside the command’s transaction so a failed command still leaves its trace. It is the only record of cost and latency, since `infer` returns no usage today.

### 6.4 Latency

Before release, measure on the test sandbox 10 calls each with `--local` and `--gateway` on a 6_000-character Cartographer chunk. Keep `--local` unless `--gateway` is at least 2× faster. The result goes in `notes/handover.md`.

## 7. Python changes

### 7.1 CLI

* New global option `--conversation <key>`. When `PROMETEO_BACKEND` is set, it is required and `--db` is derived from it (§5.1). `--db` stays for tests and local use without a backend.
* New global option `--json` (§7.3).
* `reply`, `scope`, and a new `text` command read their text from stdin when the argument is `-`. The plugin always uses `-`.
* New command `text -`: runs `free_text_event()` and dispatches to `scope` or `reply`. With no open turn it exits with status 3 and prints nothing, so the plugin can release the message to the agent if it claimed it by mistake.
* `ingest` accepts `-` plus `--name <file name>` to read the bytes from stdin, `--topic <item_id>` to attach into an existing topic, and a URL (`http`/`https`) which the CLI downloads with a 20 MB cap and a 30 s timeout. `.pdf`, `.epub`, and `.docx` files (or `%PDF-` bytes) are converted to markdown via `PROMETEO_PDF2MD` inside `ingest.py` before parsing.
* Multi-source topic commands: `topic new <title>` (creates and focuses an empty topic), `topic list` (alias for `sessions`), `add <path_or_url> [--name ...] [--topic <item_id>]`, `sources`, and `remove-source <source_id>`.
* New command `morning --all`: for every database under `$PROMETEO_HOME/conversations`, run `morning` if that conversation’s local time is past `morning_hour` (new setting, default 8) and `last_morning_day` (new setting) is not today’s local day; then set `last_morning_day`. Prints one JSON line per conversation that has something to send, with its stored route.
* New command `status`: prints the claim state (§7.4) for the conversation, without taking the write lock.

### 7.2 Conversation store

`Store` adds the new settings fields (`route_*`, `morning_hour`, `last_morning_day`), the `model_calls` table, and the multi-source `sources` table (with `source_id` on `sections` and `chunk_outputs`, plus automatic migration from legacy single-source DBs), all handled by schema bootstrap. The runner does not know about conversations.

### 7.3 JSON output

With `--json`, every command prints one object:

```json
{
  "ok": true,
  "conversation": "telegram:default:-1001234567890",
  "messages": ["Session: … · attn_2017 · discussing\n…", "…"],
  "item_id": "attn_2017",
  "bite_id": "b7Kq2",
  "phase": "DISCUSSING",
  "buttons": [{"label": "Go deeper", "event": "reply", "arg": "go deeper"}, {"label": "Start check", "event": "test"}],
  "claims": "reply",
  "error": null
}
```

* `messages` is the runner’s text split at paragraph boundaries into parts of at most 3_800 characters, never inside a fenced block. The session line stays at the top of the first part.
* `item_id`, `bite_id`, `phase` are read from the store after the command, for the focused item. All three are `null` with no focus.
* `buttons` are derived from the phase after the command, as in §14 of the MVP spec. Phase 1 renders them as a text hint line under the last part (`/prometeo_test` to start the check, and so on).
* `claims` is `free_text_event()` after the command.
* A skill failure is `ok: true` with the runner’s failure note in `messages`, since the runner already writes that note. `ok: false` is for errors that stopped the command (missing conversation, bad arguments, backend misconfiguration), with `error` set and no state change.

### 7.4 Claim state file

After every command that commits, the CLI writes `$PROMETEO_HOME/conversations/<slug>.state.json` atomically (temp file and rename):

```json
{"conversation": "telegram:default:123456789", "claims": "reply", "item_id": "attn_2017", "bite_id": "b7Kq2", "updated_at": "2026-09-24T19:00:00Z"}
```

The plugin trusts it only as a hint. The CLI’s `text` command re-checks the phase under the lock and exits 3 when there is nothing to claim.

## 8. Skill prompts

Four files in `src/prometeo/prompts/`, shipped as package data: `cartographer.md`, `bite.md`, `judge.md`, `scope.md`. Each is the model’s full instructions for that skill: the pedagogical contract in two or three sentences, the input fields it will see, the output object with every field the validator in `skills.py` checks, and the obligations below. None of them mentions OpenClaw, Telegram, the session line, or the fork line except to forbid writing them.

| Skill | Must state | Source |
|---|---|---|
| Cartographer | `mode: map` extracts principles, not trivia; supporting facts go in `supporting_context`; edges are dependencies, not document order; reuse a `matrix_keys` key when the section states the same idea; every node aims for one worked example, one visualization (`ascii` or `prose`), two angles with different labels. `mode: repair` fills only the named node’s gaps and returns only that node. `mode: link` proposes cross-source prerequisite edges across existing keys in a multi-source topic | MVP §5, D11–D13, D21 |
| Daily Bite | `turn: open` teaches with no probe; `turn: coach` answers the learner’s challenge or rephrase and never grades; synthesize across `source_excerpts` when a concept spans multiple sources; never write the fork line or the session line; `kind: diagnostic` is short and invites the check | MVP §7, D14 |
| Judge / Quiz | `quiz.md` generates MCQ and True/False spaced-repetition questions grounded in principles (and optional multi-source `source_excerpts`); never name commands or write session/fork lines | Spaced Quiz Framework §2–§3 |
| Scope | Map the learner’s description to section ids from the given outline only (`section_ids` for single-source outlines; `selections: [{source_id, section_ids}]` when outline entries include `source_id` and `source_title`); return an empty list when nothing matches | MVP §4.6 |

The model acceptance checks of the MVP spec (A1, A2, A6–A9, A13, A14, A32, A33, A38, A42) are run with this backend on the test sandbox before the plugin is released (§12).

## 9. The Prometeo OpenClaw plugin

### 9.1 Files

```text
openclaw/plugin/
  package.json
  openclaw.plugin.json      id "prometeo", name, description
  index.js                  registration only
  lib/conversation.js       §5.2
  lib/run.js                spawning the CLI, per-conversation queue
  lib/claim.js              §9.3
  lib/morning.js            §9.5
  test/*.test.js            node --test, no network
```

### 9.2 Commands

Registered with `api.registerCommand`, `requireAuth: true`. Each handler resolves the conversation (§5.2), refuses on failure (O3), enqueues the job on that conversation’s queue (O8), and runs:

```text
<PROMETEO_BIN> --conversation <key> --json <event> [args] 
```

with `execFile` (no shell), text on stdin, and an environment containing only `PATH`, `HOME`, `PROMETEO_*`, and `OPENCLAW_STATE_DIR`.

| Command | Event | Menu |
|---|---|---|
| `/prometeo_sessions` | `sessions` | yes |
| `/prometeo_today` | `today` | yes |
| `/prometeo_pause` | `pause` | yes |
| `/prometeo_snooze` | `snooze` | yes |
| `/prometeo_ingest <url>` | `ingest <url>` | no |
| `/prometeo_topic [title]` | with a title, `topic new -`; without one, `sessions` | no |
| `/prometeo_add <url>` | `add <url>` (adds a source to the focused topic) | no |
| `/prometeo_sources` | `sources` | no |
| `/prometeo_remove_source <source_id>` | `remove-source <source_id>` | no |
| `/prometeo_scope <answer>` | `scope -` | no |
| `/prometeo_test` | `test` | no |
| `/prometeo_another` | `another` | no |
| `/prometeo_wrap` | `wrap` | no |
| `/prometeo_review <key>` | `review <key>` | no |
| `/prometeo_use <item_id>` | `use <item_id>` | no |
| `/prometeo_stop` | `stop` after a confirmation: the first call answers with a warning and asks for `/prometeo_stop yes` | no |
| `/prometeo_resume [item_id]` | without an id, `sessions` filtered to stopped items; with one, `resume <item_id>` | no |

The handler returns the first `messages` part as its reply, so OpenClaw posts it to the same chat through the normal command path. The other parts are sent with `openclaw message send` to the key’s route, in order, after the reply (O9).

### 9.3 Free text

The `inbound_claim` handler:

1. Ignores messages that start with `/`.
2. Resolves the conversation (§5.2). On failure it does not claim.
3. Reads the claim state file (§7.4). No file, or `claims: null`, means no claim.
4. In a group, claims only if the message replies to a message sent by the bot (the inbound `replyToSender` field, or its equivalent confirmed in §14).
5. Claims the message and enqueues `text -` with the message body on stdin. Exit status 3 means the state changed in the meantime; the plugin then hands the message back to the agent if the hook allows it, and otherwise answers with the one-line note naming the commands that apply.

The reply is posted the same way as a command reply.

### 9.4 Slow jobs

Mapping takes minutes, and every skill call takes about 10 s (F4). If a job has not finished after 3 s, the plugin sends a short “Working on it…” message to the key’s route. If the handler’s time limit (confirmed in §14) is shorter than the job’s, the handler returns the acknowledgement and the job’s messages are sent with `openclaw message send` when it finishes, to the route captured at ingress. Job time limits: 60 minutes for `scope` (it may map), 5 minutes for everything else. A job that hits its limit is killed; the runner’s transaction rolls back; the plugin sends the failure line.

### 9.5 Morning

A timer started on `gateway_start` runs every 15 minutes: `prometeo --json morning --all`. For each output line it sends the messages with `openclaw message send --channel --account --target [--thread-id]` from the line’s stored route. OpenClaw cron is not used, since its runs are `cron:` sessions with no chat (F6).

### 9.6 Logging

One JSON line per event to `$PROMETEO_HOME/plugin.jsonl`: time, kind (`command`, `claim`, `skip`, `refuse`, `send`, `morning`), command, conversation key, the raw fields the key was built from, exit status, elapsed time. No message text. This is how a misrouted message is debugged.

## 10. `SKILL.md`

`openclaw/skills/prometeo/SKILL.md`, loaded through `skills.load.extraDirs`. Short. It says:

* Prometeo is a study coach that runs through `/prometeo_*` commands. It lists the four menu commands and `/prometeo_ingest`.
* The agent never runs the `prometeo` CLI, never writes or summarizes a Prometeo lesson, probe, or result, and never sends messages on Prometeo’s behalf. If the user asks the agent to study something, it suggests `/prometeo_ingest <url>` and stops.
* When a lesson is open in the chat, the user’s replies go to Prometeo directly; the agent will not see them.

## 11. Deploy

Deploy is a local script, specific to one machine, kept out of the repo (`scripts/deploy_*.py` is ignored). It fixes its one target host inside the script and has no host option.

Steps:

1. Export the git working tree (tracked and untracked non-ignored files, no `.git`, no `.env`) to a tarball. `--committed` exports `HEAD` only.
2. Copy it into the container and extract to `~/prometeo`.
3. Create or reuse `~/prometeo/.venv` and `pip install ~/prometeo`. If `fsrs==6.3.2` does not install on Python 3.14, stop and report; do not change the pin from the deploy script.
4. Create `$PROMETEO_HOME/conversations`.
5. With `openclaw config`, append `~/prometeo/openclaw/plugin` to `plugins.load.paths`, set `plugins.entries.prometeo.enabled` to true and `plugins.entries.prometeo.hooks.allowConversationAccess` to true (required for `before_prompt_build` on OpenClaw `2026.12.17`), set `channels.telegram.commands.nativeSkills` to false if needed so Telegram's 100-command cap does not truncate `/prometeo_*` commands, append `~/prometeo/openclaw/skills` to `skills.load.extraDirs`, and append `prometeo` to `tools.alsoAllow`. Each change is skipped when already present. The plugin’s config gets `PROMETEO_BIN`, `PROMETEO_HOME`, `PROMETEO_BACKEND=openclaw-infer`, `PROMETEO_INFER_TRANSPORT=gateway`, and `PROMETEO_PDF2MD` when a converter exists.
6. Restart the gateway process and wait for `openclaw health`. The restart affects the whole gateway; Telegram may be silent for 10–15 s.
7. Verify: the plugin is listed as loaded; `prometeo --version`; `prometeo --conversation test:default:0 --json sessions` returns `ok: true`; one `infer` smoke call returns JSON.

Options: `--dry-run` (print what would change, touch nothing), `--status` (step 7 only), `--no-restart`.

The script never edits other projects’ files, never runs `git pull` in the container, and never changes file ownership on the host.

## 12. Acceptance checks

Unit tests run offline. The plugin is tested with `node --test` against fake handler contexts and a fake `prometeo` executable; the backend against a fake `openclaw` executable on `PATH`.

| # | Given | Expect |
|---|---|---|
| B1 | Fake `openclaw` returning the F2 envelope with a JSON object in `outputs[0].text` | The backend returns that object |
| B2 | The same, with the object inside a code fence | The fence is stripped and the object returned |
| B3 | Fake `openclaw` exiting 1, or returning `ok: false`, or empty text, or text that is not an object | The backend raises; `call_skill` retries once with `validation_error`, then `SkillFailure`; no state change |
| B4 | A payload whose prompt exceeds 120_000 bytes | Raises before any subprocess starts |
| B5 | `judge_samples = 3` with `openclaw-infer` | The CLI refuses to start and names the setting |
| B6 | `PROMETEO_BACKEND` set and no `--conversation` | `ok: false`, no database file created |
| B7 | Two conversation keys, a bite open in the first | `sessions` in the second shows nothing; `reply` in the second is refused; the first’s pending bite is unchanged |
| B8 | A group context where `senderId` differs from the chat id | The key uses the chat id |
| B9 | A context whose chat field and session key disagree | Refused, logged, CLI not started |
| B10 | A context with session key `agent:main:explicit:<uuid>` and no chat field | Refused, logged, CLI not started |
| B11 | A forum topic context | The key ends in `:t<thread_id>`; replies carry that thread |
| B12 | Two commands from one conversation sent 10 ms apart | They run in arrival order; the second sees the first’s commit |
| B13 | Commands from a DM and a group at the same time, with the fake CLI sleeping 1 s | Both finish in about 1 s; each reply goes to its own route |
| B14 | Free text in a DM with `claims: null` | Not claimed; the agent receives it |
| B15 | Free text in a DM with `claims: reply` | Claimed; `text -` runs with the body on stdin |
| B16 | Free text in a group with `claims: reply` that is not a reply to the bot | Not claimed |
| B17 | A claimed message where `text -` exits 3 | No Prometeo turn is sent as if it were a reply; the message is handed back or answered with the applies line |
| B18 | A runner turn of 9_000 characters with a fenced ASCII figure | Split into parts ≤ 3_800 characters; the fence is intact; the session line is on the first part only |
| B19 | `morning --all` with three conversations: one due, one already sent today, one before `morning_hour` | One line, for the due conversation, with its stored route; its `last_morning_day` is set |
| B20 | A job that outlives the handler limit | The acknowledgement is the reply; the result is sent later to the route captured at ingress, even if another chat was active in between |
| B21 | A command in any context | `plugin.jsonl` has one line with the key and the raw fields, and no message text |
| B22 | The local deploy script with `--dry-run` | Prints its fixed host and the planned changes; no SSH write command runs; there is no way to pass another host. Checked by hand, since the script is not in the repo |

On the test sandbox, after deploy, by hand:

| # | Given | Expect |
|---|---|---|
| B30 | The MVP’s model checks with `openclaw-infer` | Pass at 4 of 5 as in MVP §10 |
| B31 | One full bite in a DM: ingest, scope, `yes`, today, reply, test, reply, wrap | Every message in that DM; one `reviews` row; `model_calls` rows for each skill |
| B32 | The same in a group, while a DM bite is open | The DM bite is untouched; nothing from the group appears in the DM |
| B33 | Unrelated chatter in the group during an open bite | Not graded; the agent behaves as before |
| B34 | The next morning | One reminder per chat with something to offer, each in its own chat |

## 13. Build order

1. Backend (§6) with B1–B5, and the four prompts (§8). Run B30 from the sandbox shell with `--db` before any plugin exists.
2. Conversation store, `--conversation`, `--json`, the claim file, `text`, `ingest -`/URL, `morning --all` (§7) with B6, B7, B18, B19.
3. Confirm the §14 items on the test sandbox and fix §5.2 and §9.3 to the observed fields.
4. Plugin (§9) with B8–B17, B20, B21.
5. `SKILL.md` (§10).
6. Deploy script (§11) with B22, then deploy and run B31–B34.
7. Phase 2: inline buttons through `--presentation` with callback data `<event>:<item_id>:<bite_id>` within 64 bytes; PDF ingest with the TOC as outline; the Grokbot backend.

## 14. To confirm on the test sandbox before step 4

Read from the installed OpenClaw `2026.7.1-2` docs and code, and from a temporary logging-only handler if the docs are not enough. Each answer is written back into this spec.

* Which `PluginCommandContext` field carries the chat id for a Telegram DM, a group, and a forum topic, and its exact format (`telegram:<id>`, bare id, or other).
* The `inbound_claim` event and return shape: how to claim, how to reply, whether a claimed message can be released to the agent, and which field says the message replies to the bot.
* Whether `inbound_claim` sees messages from unauthorized senders, and how to check authorization there.
* The command handler’s time limit, and whether a handler may return several messages.
* Whether `gateway_start` (or a service API) is the right place for the morning timer, and how a plugin sends a message from the runtime without spawning `openclaw message send`.
* Whether Telegram group privacy mode on the bot lets it see non-command replies in groups.

### Resolved from the OpenClaw plugin docs (not rechecked live on the test sandbox)

* On the test sandbox, a Telegram command context has `channelId: "telegram"` (the channel name). The chat id is `to`, shaped `telegram:<chat id>` for both a DM and a group. A DM `from` matches `to`. A group `from` is `telegram:group:<chat id>` and is not used as the chat. `channelId` counts only when it is a numeric chat id. The session key is used when it matches `…:<channel>:(direct|group|channel):<id>`. A DM checked on 2026-09-24 had `to: telegram:<chat id>` and `sessionKey: agent:main:telegram:direct:<chat id>`.
* `inbound_claim` claims by returning `{ claim: true, text }`. Returning `{ claim: false }` hands the message back. A group message is a reply to the bot when `replyToSender` is set. `isAuthorizedSender === false` is not claimed. Current OpenClaw builds invoke this hook only for a plugin-bound conversation, so a broadcast claim still depends on that host behavior.
* The command handler returns `{ text }` for the first part. There is no published handler time limit; the plugin waits `PROMETEO_HANDLER_LIMIT_MS` (default 90s) and then returns “Working on it…”. Later parts and late results go out with `openclaw message send` to the route captured at ingress.
* The morning timer starts on `gateway_start`. Sends from that timer use `openclaw message send`.
* Group privacy mode was not checked on the bot.
