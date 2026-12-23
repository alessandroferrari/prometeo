# Spaced Quiz Framework

**Status:** implemented.
**Depends on:** `specs/skills-3-6-mvp.md` (ingest, scope, Cartographer, Strategist, session management), `specs/openclaw-backend.md` (backend, conversation store, plugin, buttons), `specs/openclaw-agent-handover.md` (agent tools, inbound capture, context block, background mapping).
**Supersedes:**
* In `specs/skills-3-6-mvp.md`: immediate post-bite probing (`test` → `AWAITING_REPLY` → Skill 6 Judge), D8, D12 (reviews-before-new ordering), D14, §7 `probe`, §8 Judge, and the `AWAITING_REPLY` phase.
* In `specs/openclaw-backend.md` and `specs/openclaw-agent-handover.md`: `/prometeo_test`, `judge.md`, `AWAITING_REPLY`, and `state.focus.probe` (replaced by `/prometeo_done`, `/prometeo_quiz`, `/prometeo_answer`, `quiz.md`, `QUIZZING`, and `state.focus.quiz`).

Everything else (ingest, scope, Cartographer, DAG/pruning, coaching bites, multi-session focus, background mapping, OpenClaw plugin & agent handover) stands.

## 1. Why

The previous loop verified a concept immediately after teaching it, via a free-text essay probe graded by an LLM Judge:

1. **Immediate testing defeats spaced repetition.** Passing a probe minutes after reading an explanation measures short-term reading comprehension, not memory retention across days.
2. **Long free-text replies are painful on mobile Telegram.** Retyping the learning bite on a phone keyboard adds friction and makes daily practice easy to skip.
3. **LLM judging adds latency.** Under `openclaw-infer` (~10 s per CLI call), probing + judging added two slow model round-trips per concept.

## 2. Two-Part Learning Paradigm

### Part 1 — Learning Bite (unchanged in pedagogy)

* A new concept opens via Skill 5 (`open` + `coach`) in `DISCUSSING`: principle, worked example, ASCII/prose visualization, and multiple angles.
* The learner may ask questions, challenge, rephrase, or go deeper (`reply`). Nothing is graded.
* When finished absorbing the bite, the learner runs `done` (tapping `[Done]` or saying "got it / done").
* `done` does **not** test the concept today. Instead:
  * If the concept has no card yet, Python stores an initial unreviewed FSRS `Card(due=day_end(now))` with `mastery_probability = 0.0` and `last_rating = "studied"`.
  * Because `due == day_end(now)` (start of the next local day), `due < day_end(now)` is `False` today and `True` starting tomorrow.
  * The concept is pruned from `new_route` and unlocks its dependents (`last_rating != "again"`), while **not** yet counting as `known` (which still requires `last_rating` in `{"good", "easy"}` and retrievability ≥ `desired_retention`).
  * For a refresher bite opened via `review <concept_key>` on an already-carded concept, `done` sets `due = day_end(now)` without inflating FSRS stability or changing `last_rating`.

### Part 2 — Spaced-Repetition Verification Quiz (Multiple Choice & True/False)

* Every day starts with **Part 1 (today's new learning bite)** whenever unlocked new concepts remain.
* Immediately after finishing Part 1 with `done` (for `new` or `diagnostic` bites), if due reviews from **previous days** (`due < day_end(now)`) exist, Prometeo **automatically transitions into Part 2 (`QUIZZING`)**: a rapid-fire series of **3 to 5 quick Multiple Choice (A–D) and True/False questions** covering those earlier topics (never the concept just studied today, whose `due == day_end(now)`).
* When no new learning bites remain (the session is caught up on new concepts, or new concepts are locked behind an `again` prerequisite), `today` / `morning` goes directly to `QUIZZING` for due reviews. The learner can also start a quiz anytime via `quiz` (`/prometeo_quiz`).
* **Single LLM call per quiz batch.** Python plans the exact question slots (`quiz_map.plan_quiz`), calls Skill 6 (`quiz`) once to generate all questions + explanations (including multi-source `source_excerpts` within the 2_000-character per-concept budget when a concept spans multiple documents in a topic), and shuffles MC choices in Python to eliminate LLM position bias.
* **Instant deterministic grading.** Every answer (`A`/`B`/`C`/`D` via inline Telegram button or text, or `True`/`False`) is graded in Python with zero model calls:
  * Immediate feedback (`✓ Correct` / `✗ Not quite — the answer is ...`) + 1–2 sentence principle-grounded explanation + next question.
  * Unparseable input does not count as wrong and does not advance the quiz.
* **FSRS update on completion.** When the last question is answered, Python aggregates results per concept and updates each concept's FSRS card via `scheduler.review_card`:
  * `k == n` (100% correct) → `good`
  * `0 < k < n` and `k / n >= 0.5` (e.g. 1/2 or 2/3) → `hard` (`failure_reason: "partial"`)
  * `k / n < 0.5` (e.g. 0/1, 0/2, 1/3) → `again` (`failure_reason: "missed_quiz"`)
* After the quiz summary, the item enters `BITE_DONE`: `another` opens another learning bite if unlocked new concepts remain (or the next quiz batch if no new concepts remain); `quiz` (offered via a `[More quiz]` button when additional due reviews remain) starts another quiz batch immediately; `wrap` closes the session for today.

## 3. Decisions

| # | Decision | Why |
|---|---|---|
| Q1 | Learning bites end with `done`, never an immediate check. First quiz is scheduled for `day_end(now)` (next local day). | Enforces real spaced repetition across days. |
| Q2 | New/diagnostic learning bites run first on `today`/`morning`; `done` automatically transitions into `QUIZZING` when earlier concepts are due. If no new concepts are available (caught up or blocked), `today` goes straight to `QUIZZING`. | Every daily session delivers Part 1 (new learning bite) followed immediately by Part 2 (spaced-repetition quiz on previous days' topics). |
| Q3 | Quiz batch size defaults to `quiz_min_questions = 4`, `quiz_max_questions = 5`, `quiz_max_per_concept = 3`. | 1 due concept → 3 questions; 2 due → 4 (2 each); 3 due → 4; 4 due → 4; 5+ due → 5. Always multiple quick questions, never a single coin-flip. |
| Q4 | Python plans slots (`concept_key`, `question_type`) and shuffles MC choices A–D. | Prime directive: LLM generates content, Python owns scheduling, balance, and position randomization. |
| Q5 | All questions in a quiz batch are generated in one Skill 6 (`quiz`) call, then graded deterministically in Python. | Instant (<50 ms) feedback per tap on Telegram; avoids 10 s CLI startup per question. |
| Q6 | Quiz questions must test principles (mechanisms, tradeoffs, failure modes, transfer), never bare trivia, hyperparameters, or citations. | Preserves Prometeo's pedagogical contract (`prometeo-overview.md`). |
| Q7 | Inline buttons (`[A][B][C][D]`, `[True][False]`, `[Done]`, `[Go deeper]`) dispatch directly via OpenClaw's Telegram interactive callback handler (`prometeo:<event>[:<arg>]`, bypassing the agent LLM; long payloads fall back to slash commands). Free-text answers still route via `prometeo_event answer` with raw inbound capture. | One-tap phone UX on Telegram, with natural-language fallback preserved. |
| Q8 | `correct` and `explanation` are never written to `state_snapshot()`, `.state.json`, or the `[Prometeo]` context block. | The host agent cannot accidentally leak answers. |
| Q9 | Pausing, snoozing, switching sessions, or silence mid-quiz preserves progress in `pending.quiz_json` and writes no FSRS cards until the quiz finishes. | Preserves D17 (missed/paused day never fails a card). |

## 4. FSM Phases & Commands

| Phase | Allowed events |
|---|---|
| `SCOPING` | `scope`, `today`, `pause`, `snooze`, `stop` |
| `SYLLABUS_ACTIVE` | `today`, `another`, `quiz`, `review`, `scope`, `wrap`, `pause`, `snooze`, `stop` |
| `DISCUSSING` | `reply`, `done`, `today`, `pause`, `snooze`, `stop` |
| `QUIZZING` | `answer`, `today`, `pause`, `snooze`, `stop` |
| `BITE_DONE` | `another`, `quiz`, `review`, `wrap`, `today`, `scope`, `pause`, `snooze`, `stop` |
| `STOPPED` | `resume`, `sessions`, `use` |

## 5. Acceptance Checks

| # | Given | Expect |
|---|---|---|
| Q-A1 | New learning bite completed with `done` on Day 0 | Card created with `last_rating = "studied"`, `due == day_end(day0)`, pruned from `new_route`, not `known`, NOT due on Day 0, dependents unlocked |
| Q-A2 | `another` on Day 0 right after `done` | Opens the next new learning bite, never quizzes the Day 0 concept |
| Q-A3a | `today` or `morning` on Day 1 when unlocked new concepts remain AND 1+ earlier concepts are due | Opens today's new learning bite (`DISCUSSING`) first; completing it with `done` saves the new concept for Day 2 (`due == day_end(day1)`) and immediately starts `QUIZZING` on only the earlier due concept(s) (never today's newly studied concept) |
| Q-A3b | `today` or `morning` when no unlocked new concepts remain (caught up or locked behind `again`) and 1+ concepts are due | Goes directly to `QUIZZING` on the due concept(s) |
| Q-A4 | 2 due concepts vs 5+ due concepts | 2 due → 4 questions (2 each); 5+ due → 5 questions (1 each on 5 lowest retrievability) |
| Q-A5 | MCQ choices from Skill 6 | Shuffled in Python so `correct` tracks the right text across A–D |
| Q-A6 | `answer` with `B`, `b.`, `option b`, `2`, `true`, `F`, `falso` | Parsed cleanly; instant feedback + next question with 0 LLM calls |
| Q-A7 | Unparseable text during `QUIZZING` | Gentle nudge returned; question does not advance; no wrong answer recorded |
| Q-A8 | Completing a quiz | FSRS `review_card` runs once per quizzed concept (`100%` → `good`, `>=50%` → `hard`, `<50%` → `again`), `reviews` rows written, item enters `BITE_DONE` |
| Q-A9 | Multi-day spaced repetition (Day 0 study → Day 1 pass → Day 3 pass) | FSRS intervals expand across days (Day 0 → Day 1 → Day 3 → Day 14+) |
| Q-A10 | `pause`, `snooze`, or `use` mid-quiz | Progress kept in `pending`, no FSRS cards written; `today` resends current question |
| Q-A11 | `review <key>` refresher bite + `done` | Schedules `due = day_end(now)` without inflating existing FSRS stability |
| Q-A12 | `state_snapshot()` and `[Prometeo]` context block during `QUIZZING` | Exposes current question prompt and choices, NEVER `correct` or `explanation` |
| Q-A13 | Plugin buttons & commands | `[A][B][C][D]` / `[True][False]` map to `/prometeo_answer`; `[Done]` maps to `/prometeo_done`; `[Go deeper]` maps to `/prometeo_reply go deeper` |
