# Handover — skills 3–6 learning loop

Date: 2026-09-24. The MVP in `specs/skills-3-6-mvp.md` is implemented as a local Python package and a CLI. Nothing here is an OpenClaw skill, and nothing talks to a model or to Telegram.

## What you can run

`prometeo` is one process per command. State lives in SQLite (`PROMETEO_DB`, default `prometeo.sqlite` in the working directory).

```text
prometeo ingest <path>     markdown file or JSON bundle
prometeo scope "<answer>"  whole, section numbers, a name, a description, or yes
prometeo sessions
prometeo use <item_id>
prometeo today
prometeo reply "<text>"
prometeo test
prometeo another
prometeo wrap
prometeo review <concept_key>
prometeo pause
prometeo snooze
prometeo stop
prometeo resume <item_id>
prometeo morning
```

`ingest` stores the outline and asks for a focus. Cartographer does not run until `scope` is confirmed with `yes`. A content hash that matches an enrolled item creates nothing and points at `use <item_id>`.

Install and test:

```text
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/pip install pytest
.venv/bin/pytest
```

`fsrs` is pinned at 6.3.2. Empty `learning_steps` and `relearning_steps` send a new card to Review with an interval of at least one day. Tests turn fuzzing off. The default settings row leaves fuzzing on, retention 0.9, rollover hour 4, timezone UTC, one judge sample, quote threshold 90.

## What was built

The runner in `src/prometeo/runner.py` is the finite-state machine. Phases are `SCOPING`, `SYLLABUS_ACTIVE`, `DISCUSSING`, `AWAITING_REPLY`, `BITE_DONE`, and `STOPPED`. One item is focused. `pause` and `snooze` clear the focus and leave the open bite ungraded. `snooze` hides that session until the next local day. `stop` drops the pending bite with no rating and keeps cards in the global matrix. `morning` prints to stdout and does not move the focus.

| Piece | Where | Role |
|---|---|---|
| Markdown and JSON ingest, chunking at 6_000 characters | `ingest.py`, `textutil.py` | Outline, section ids, front matter, fenced headings ignored |
| Scope answers | `scope.py` | `whole`, section numbers, a single name, or several name hits. A description goes to the scope skill. Ids outside the outline are dropped. Mapping waits for `yes`. |
| Cartographer merge | `graph.py` | Slugify, union by `concept_key`, drop bad edges, break one cycle edge at a time, one repair call, `material_gaps` |
| Strategist | `strategist.py` | Prune, known, due reviews, unlock, diagnostic queue of at most 3. No model call. |
| Daily Bite and Judge ports | `skills.py` | Schema checks and one retry. The runner appends the fork line and writes the result message. |
| Rating map | `judge_map.py` | Quote check, then the §8 table, then the first-check cap (`easy` on a `kind: new` bite becomes `good`). |
| FSRS write | `runner.py` | `review_card` and `get_card_retrievability` are the only writers of `due` and `mastery_probability`. |
| Store | `store.py` | `settings`, `items`, `sections`, `chunk_outputs`, `nodes`, `edges`, `cards`, `pending`, `reviews`, `focus`, `cycle_log` |

`src/prometeo/skills.py` is that validation layer. It is not an agent skill definition. There is no `SKILL.md` and no command menu.

## What is not built

OpenClaw is the host agent the skill calls were meant to run inside. Telegram is the channel into that host, not a model backend. Neither exists here.

The CLI model hook raises `No model backend is configured` as soon as Cartographer, a bite, the Judge, or the scope resolver needs a call. Tests inject a stub callable `(skill, payload, temperature) -> dict`. A live lesson, a real probe, and the model acceptance checks (the spec’s A1, A2, A6–A9, A13, A14, A32, A33, A38, A42, run 4 of 5) have not been executed.

Also absent, as the spec left them out: Radar, Enricher, profiles, an intent adapter, and the Telegram button mapping in §14.

## Checks that passed

`tests/test_acceptance.py` — 28 tests, all passing on 2026-09-24 — covers the deterministic contract: outline parsing, scope expansion, chunking, cycle repair, repair that keeps a thin node, BM25 vocabulary cap, strategist ordering, the rating table, quote folding, judge-sample median, FSRS intervals, and the session commands (coach vs grade, wrap, snooze, focus, stale `bite_id`, judge retry, re-scope).

A CLI smoke on a two-section note listed the outline, expanded focus `1` to `1` and `1.1`, and stopped on `yes` with the missing-backend message. Scope stayed saved so a later confirm can resume from the chunk cache.

## Notes for the next change

- Skill calls take a callable. An OpenClaw backend is that callable plus a `SKILL.md` that maps host commands onto `Runner` methods. The runner events stay the ones in §9.
- `rank_bm25` gives a negative score when a term is in every document. `bm25.py` keeps a key when the chunk shares a token with its title or principle, and drops keys with no shared token. That is what lets a one-card matrix still show `softmax`.
- Confirming a scope and failing mid-map leaves the item in `SCOPING` with the scope saved and successful chunks cached. Saying `yes` again resumes.
- The diagnostic queue is computed once, on the first successful DAG persist, and is only filtered after that.
