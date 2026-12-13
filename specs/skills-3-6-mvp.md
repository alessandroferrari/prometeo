# Skills 3–6 MVP Proposal

**Status:** proposal for review. Not an implementation prompt yet.
**Depends on:** `prometeo-overview.md` (pedagogical contract, prime directive, direct-ingest path).
**Scope:** the learning loop only. Radar, Enricher, profiles, and messaging adapters stay out.

The MVP is usable on sources you already care about. Each session is a **topic** containing `0..N` sources (a single document is simply a 1-source topic): a unified concept graph, per-source scopes, and a route. Several topics can be enrolled at once, and you interleave them by focusing one at a time. A bite is taught through a coaching conversation, and `py-fsrs` (`fsrs` on PyPI, FSRS 6) stores a card only after you choose the knowledge check. A `concept_key` mastered in one session prunes the same idea in the others; Cartographer is shown the keys you already hold so the same idea gets the same key (D21).

## 1. What “done” means

You can run the learning loop against a local store:

1. `ingest` a document you chose (starting a 1-source topic), or create a multi-document topic with `topic new "<title>"` and attach documents with `add` (or `ingest --topic <item_id>`). The runner shows the outline(s) and asks whether you want the whole document/topic or a focus. Cartographer does not run until you answer. `sources` lists the topic's sources and `remove-source <source_id>` drops one.
2. `sessions` lists every enrolled source, its status, its due reviews, and which one is focused.
3. `today` opens one idea in the focused session: a lesson with an example, a figure, and more than one angle, then a coaching conversation. If that session already has a bite open, `today` resends the last outbound turn of that bite.
4. `reply` continues the focused conversation. You can challenge the idea or rephrase it. Nothing is graded.
5. `test` asks for the probe in the focused session. The next `reply` is the knowledge check. The runner updates the FSRS card, then asks whether you want another bite in this session or to wrap this session up for the day.
6. `another` opens the next idea in the same session. `review <concept_key>` opens one of the session’s already-met ideas right away, as a review (D21). `use <item_id>` parks the focused session without grading it and focuses another. `wrap` applies to the focused session only. `pause` parks the focused session and leaves learning, so you can do other things with the agent; `snooze` does the same and also hides that session until tomorrow. `stop` ends programmed learning for the focused material. Silence does none of these: the open bite stays where it is.

Every outbound turn starts with a session line written by the runner, so the focused source is visible before the lesson, the coach, the probe, and the end-of-bite question. §9 spells out the line and the focus rules.

These names are runner events, not skills and not natural language. Each adapter picks its own syntax for them: `prometeo pause` on the CLI (§9, Commands), `/prometeo_pause` or a button on Telegram (§14).

Success is the pedagogical contract: the schedulable unit is a principle, the conversation is where understanding gets built, the probe asks you to explain / contrast / apply, and a missing hyperparameter is not a failure. A worked session is in §13.

## 2. Out of this MVP

* Skills 1 and 2. Artifact input exists on the Cartographer and Daily Bite payloads as an empty list, so Enricher can be added later without a schema break.
* Intent adapter, Telegram, Grokbot. The runner is a CLI over the same calls the Orchestrator will make. The only push surface is `morning`, which prints to stdout for a system cron to redirect (§9). §14 fixes how the Telegram adapter will map onto the runner, so the runner does not change when it is built.
* Semantic “do I already know this?” via embeddings or a second LLM. Pruning is dictionary intersection on `concept_key`. Lexical ranking (BM25) is used only to choose which existing key names Cartographer is shown (§5), never to decide what is known.
* Graded hints during the probe. Once `test` has been sent, the next reply is judged as it stands. Coaching happens before that, in `DISCUSSING`.
* Pruning a subtree from a diagnostic result. A diagnostic concept that passes is pruned like any other concept; its dependents still get taught (§12).
* Rendered figures. Visualizations are `ascii` or `prose` only, so they survive a terminal and a chat message.

## 3. Decisions

These are the choices the rest of the spec assumes. Overturn any of them before implementation.

| # | Decision | Why |
|---|---|---|
| D1 | Global identity is `concept_key` (snake_case). The item-local id is `{item_id}:{concept_key}` and is not the FSRS key. | The overview requires a global competency matrix and forbids the LLM from guessing what you know. Intersection needs a shared key. |
| D2 | Python slugifies whatever the model returns. The model does not own key hygiene. | Same key on two ingests must collide. |
| D3 | Cross-item transfer hits only on key collision. No alias table in the MVP. | Alias reconciliation is a later skill. Wrong collisions are a known limit. |
| D4 | A concept that has a card is never taught as new: it is **pruned** from the new route and comes back only as a review. A concept is reported as **known** when its card’s `last_rating` is `good` or `easy` and its current retrievability is ≥ `scheduler.desired_retention`. `known` is a label for the learner, not an input to the selector. A card is a review once its `due` falls before the end of the current local day (§4), known or not. The scheduler has no learning or relearning steps, so every rating schedules in days, not minutes. | “Prune” means don’t re-teach, and having met the idea is enough for that; how well it was met is the review schedule’s job. A fresh `again` or `hard` has high retrievability but must never be reported as known. Minute-scale steps would re-teach a failed concept on the next `another`. Grouping reviews by local day means a card due at 14:00 is offered by the 08:00 `morning`. |
| D5 | Cold start: when an item’s DAG is first persisted, Python stores up to 3 of its unlocked new concepts (D10) as the item’s diagnostic queue, ranked by descendant count. On an empty matrix these are the roots. Each is opened by Skill 5 as a short `kind: diagnostic` bite that invites the check early. An entry leaves the queue once it has a card or leaves the DAG. | Strategist still chooses the cold concepts. Capping them avoids a trivia quiz. A learner who already has the idea can pass it in one exchange. The matrix only knows what was studied in Prometeo, and a new source’s entry points are where outside knowledge is most likely. |
| D6 | The queue is computed once. Re-scoping never refills it. | One overlapping key says little about the rest of a new source, so overlap does not switch diagnostics off. Recomputing on re-scope would re-diagnose a learner in the middle of a route. |
| D7 | Edge direction is prerequisite → dependent (`depends_on`). `networkx` topological order is the syllabus order. Outline order is a tie-break only. | Prime directive: the LLM does not sort the syllabus. |
| D8 | The Judge’s model call reports evidence per rubric criterion, with quotes from the reply. Python checks the quotes and maps the rubric to an FSRS `Rating` (`again \| hard \| good \| easy`). Nothing in Skill 6 emits `due`, stability, or `mastery_probability`. | Memory decay is `Scheduler.review_card`. Retrievability is `Scheduler.get_card_retrievability`. The model finds evidence; code decides the rating, so grading is consistent and auditable. |
| D9 | `mastery_probability` in the matrix **is** current retrievability. Nothing else writes it. | One number, one owner. |
| D10 | A concept is **new** when it has no card. A new concept unlocks when every prerequisite has a card whose `last_rating` is not `again`. A prerequisite whose latest rating is `again` blocks its new dependents, including after a later lapse. A concept that already has a card comes back only as a review. | MVP knowledge tracing is the DAG plus FSRS, not a second model. `hard` is a pass in FSRS and can carry an interval of weeks; blocking on it would stall the route on a partly understood idea. `again` means the idea is missing. One rule, computable from the card row. |
| D11 | Cartographer is called once per in-scope section chunk, in `(source_order, section_order, chunk)` order. A deterministic merge unions nodes by `concept_key` and unions edges. For topics with more than one scoped source and at least two concepts, a single `mode: link` pass proposes cross-source prerequisite edges over the merged concept list (degrading gracefully if it fails). Cycles are broken one at a time: drop a `link`-origin edge before a `chunk`-origin edge, and within each group drop the edge whose `dst` comes latest in `(source_order, section_order, concept_key)`. | Long and multi-document sources must not arrive as one blob; upload order must not hide cross-PDF prerequisites. Cycle repair is graph code, with one deterministic rule. |
| D12 | The selector offers one concept at a time from the focused session: a queued diagnostic first, then the due review on that item with the lowest current retrievability, then the first unlocked new concept in its topo order. The next bite in that session starts only when the learner asks for another. | Reviews still outrank new material. A busy day is one bite, or none. A free day is as many as they ask for, including across sessions via `use`. |
| D13 | Every node aims for teaching material: at least one worked example, one visualization, and two angles with different labels. A node with a valid principle is never dropped for missing material. The runner makes one repair call for a short node; any gap left is filled by Skill 5 when it opens the bite. | A bite needs more than one way into the idea. Dropping a load-bearing principle over a malformed figure would also drop its edges and misplace its dependents. |
| D14 | The day’s concept opens a coaching conversation. Skill 5 does not send the probe in that opening. The runner ends each coaching turn with a fixed fork line asking whether to go deeper or start the knowledge check. FSRS runs only on the reply to the probe. | Understanding is built by challenge and rephrase. The test is a separate choice, not the price of admission to the lesson. |
| D15 | The fork is two runner commands, `reply` and `test`. Free text is always coaching. No model call decides which one you meant. | Prime directive: control flow stays in the runner. |
| D16 | After ingest or `add`, and before any mapping, the runner asks: the whole document/topic, or a focus. A focus is section numbers (or `s1:3 s2:whole` across multiple sources), section/source names, or a short description. Scope is stored per source; learning is the DAG of the confirmed sections only. Adding a new source to an active topic scopes only the newly added unscoped source(s) and reuses cached chunk outputs for existing sources. | A 700-page book or multi-PDF bundle must not become the syllabus by default. Unselected chapters stay in the bundle and out of the route, and adding a new PDF never forces re-mapping earlier ones. |
| D17 | Silence, `pause`, and `snooze` do not advance any route and do not write a card. The open bite stays open. `pause` and `snooze` also clear the focus, so the learner can use the agent for other things. `snooze` additionally hides that session until the next local day, when the morning message offers the same bite back. | A missed day is not a failed review. The idea waits. Other sessions are not opened in its place. Leaving learning must not require ending a book. |
| D18 | After a judged bite, the runner asks: another in this session, or wrap this session up. `wrap` starts nothing else in that session until the next local day unless the learner runs `another`. `another` runs that session’s selector immediately. | The learner sets the length of the session’s day. The cron job does not switch sessions. |
| D19 | `stop` ends programmed learning for the focused item. Its pending work is dropped with no rating. Cards already stored stay in the global matrix. Other sessions are untouched. `resume <item_id>` puts that item back on its route and focuses it. | Being fed up with one book is not the same as forgetting it, or as stopping the others. |
| D20 | Many sessions may be enrolled. At most one is focused. Commands with no item id apply only to the focused session. Focus changes only through explicit commands: `use`, `ingest`, and `resume` set it; `pause`, `snooze`, and `stop` clear it. Switching parks the previous session’s open bite with no rating. With no focus, free text is not a Prometeo reply: on Telegram it goes to the host agent. The runner, not the model, writes the session line on every outbound turn. | Interleaving is explicit. A reply cannot be routed by guessing which book you meant, or whether you meant the book at all. |
| D21 | Cartographer receives the matrix’s keys (key + principle) as vocabulary and reuses one when the section states the same idea. Pruning is still dictionary intersection in Python. The mapping message lists the item’s concepts that already have a card, and `review <concept_key>` opens any of them right away as a review bite taught from this item’s node. | Cross-item transfer needs the same slug. A wrong reuse would skip teaching an idea, so its effect is shown to the learner and they can undo it with one command. |
| D22 | Every session is a topic with `0..N` sources (`s1`, `s2`, …). Duplicate content hashes are blocked within the same topic but allowed across different topics (global `cards` still prevents re-teaching). Adding a source during `DISCUSSING` or `QUIZZING` stages it unscoped without altering the phase, pending bite, or DAG. `remove-source <source_id>` drops concepts whose spans belonged exclusively to that source while keeping shared concepts (stripping only the removed source's spans) and preserving all global cards. | Unifying single-source sessions and multi-PDF topics avoids branching the FSM, keeps existing single-document workflows identical, and ensures live bites are never invalidated mid-turn. |

## 4. Shared types

The runner persists these. Skills see JSON in and JSON out. Times are timezone-aware UTC. A **local day** runs from `day_rollover_hour` (settings, default 4) to the same hour the next day, in the IANA time zone of the store’s settings row. “End of the local day”, “next local day”, and a flag’s expiry all mean that boundary, so a session that runs past midnight still belongs to the day it started.

### 4.1 Ingest bundle (Orchestrator output, skill input)

Programmatic ingest is not a skill. The MVP adapter is markdown: each ATX heading is a section, and the text under a heading up to its first child heading (or the next heading at the same or higher level) is that section’s text. Lines inside fenced code blocks are never headings. A heading’s parent is the nearest preceding heading with fewer `#`; `section_id` is the parent’s id plus the heading’s index among its siblings — the first top-level heading is `1`, its first child is `1.1` — so a `###` directly under a `#` is still `1.1`. Numbering in the heading text stays in `label` and is ignored. `level` is the nesting depth, not the `#` count. Non-empty text before the first heading becomes section `0`, labelled `Front matter`, with `order` 0. A JSON bundle with the same shape is accepted after a check that ids are unique, parents exist, and `order` is a permutation (PDF/slides parsing can replace the adapter later).

`title` is the first top-level heading, else the file name. `item_id` is the slug of the title, cut to 32 characters, with `_2`, `_3`, … on collision. Each source added to a topic receives a monotonic `source_id` (`s1`, `s2`, …) and `source_order`. Standalone `ingest` of a file whose content hash matches an existing single-source item creates nothing and points to `use <item_id>`. Adding a file to a topic (`add` / `ingest --topic`) rejects duplicates within that topic (`UNIQUE(item_id, content_hash)`) while allowing the same foundational document in different topics. Files with `.pdf`, `.epub`, or `.docx` suffixes (or `%PDF-` magic bytes) are converted to markdown via `PROMETEO_PDF2MD` when configured.

```json
{
  "item_id": "attn_2017",
  "title": "Attention Is All You Need",
  "sections": [
    {
      "section_id": "3.2",
      "parent_id": "3",
      "level": 2,
      "order": 7,
      "label": "Scaled Dot-Product Attention",
      "text": "..."
    }
  ]
}
```

`section_id` is stable inside the item. `order` is the section’s position in the outline and is the only thing used to compare sections (never string comparison of ids). Cartographer never receives a raw file, and it never receives a section outside the confirmed scope (§4.6).

The runner splits each section’s `text` into chunks of at most 6_000 characters, at paragraph boundaries (a single longer paragraph is split hard). Chunking is deterministic, so chunk indexes are stable for a given text. Most sections are one chunk.

### 4.2 Concept node

```json
{
  "concept_key": "scaled_dot_product_attention",
  "title": "Scaled dot-product attention",
  "principle": "Dot-product attention is scaled by sqrt(d_k) so that softmax stays out of the saturated region as dimension grows.",
  "source_spans": [{"source_id": "s1", "source_title": "Attention Is All You Need", "section_id": "3.2", "label": "Scaled Dot-Product Attention", "chunk": 0}],
  "supporting_context": ["d_k = 64 in the base model is an illustration, not the idea."],
  "examples": [
    {
      "title": "The divisor stays behind when dimension doubles",
      "setup": "One query attends over a short sequence. The key dimension doubles; the divisor is left unchanged.",
      "walkthrough": "Each extra dimension adds another product into the score, so the scores grow. Softmax then puts almost all of the weight on the single largest score, and the other positions drop out of the lookup."
    }
  ],
  "visualizations": [
    {
      "caption": "The same scores, before and after scaling",
      "kind": "ascii",
      "body": "unscaled softmax:  one bar near 1, the rest near 0\nscaled softmax:    several bars share the weight"
    }
  ],
  "angles": [
    {
      "label": "mechanism",
      "body": "The scale tracks the key dimension because the dot product is a sum of one term per dimension."
    },
    {
      "label": "failure",
      "body": "Without the scale, attention stops being a lookup over the sequence and becomes a pointer at one token, and the gradient through the softmax collapses."
    }
  ]
}
```

| Field | Rule |
|---|---|
| `concept_key` | `^[a-z][a-z0-9_]{2,64}$` after slugify. Names the idea, not the chapter. |
| `principle` | 1–3 sentences. What is true, why, and the tradeoff when the source has one. This is what later skills teach and judge. |
| `source_spans` | Sources, sections, and chunks that contributed the idea, in `(source_order, section_order, chunk)` order. Written by the runner, not the model: every node from a Cartographer call gets that call’s span (`source_id`, `source_title`, `section_id`, `label`, `chunk`), and the merge unions them across sections and sources. Every node has at least one. |
| `supporting_context` | Optional. Non-schedulable. Facts that may appear inside an example. Never a node of their own. |
| `examples` | Target: at least one. A worked scene: `title`, `setup`, `walkthrough`. Built to make the principle visible. A number from the source may appear inside it. Recalling that number is not the idea. |
| `visualizations` | Target: at least one. A learner-facing figure: `caption`, `kind` (`ascii` \| `prose`), `body`. It shows the mechanism, the contrast, or the failure. `prose` is a picture you could sketch; `ascii` is used when a layout says more than a sentence. |
| `angles` | Target: at least two, with different `label`s. Each is a way into the same principle: `mechanism`, `contrast`, `failure`, `analogy`, or `transfer`. Two angles that restate each other fail the check. |

A node is dropped only when its `concept_key` fails the regex, its `principle` is empty, or the principle is only a name, number, citation, or setting. Teaching fields that fail their shape are dropped individually. The teaching minimums are checked **after** the merge (§5), not on each section’s output, so a later section may add only an example to an existing key. A merged node below the minimums goes to repair (§5); the runner records whatever is still missing in `material_gaps` (for example `["visualization"]`), which Skill 5 reads.

### 4.3 Edge

```json
{"src": "softmax", "dst": "scaled_dot_product_attention", "relation": "depends_on"}
```

`src` is the prerequisite. `relation` is only `depends_on` in this MVP. An edge whose endpoint is not in the merged node set is dropped.

### 4.4 Competency card

One row per `concept_key`, global across items. The FSRS `Card` is stored with its serializer (`Card.to_json()` / `Card.from_json()` in the pinned `fsrs` version; older releases name these `to_dict` / `from_dict`). Alongside it:

| Field | Owner |
|---|---|
| `concept_key` | Runner, at first sight of the key |
| `title`, `principle` | Runner, copied from the node that first produced the key. The vocabulary for `matrix_keys` (§5). Kept when that node later leaves its DAG |
| `card` | `Scheduler.review_card` only. Null until the first judged bite; “has a card” means non-null |
| `mastery_probability` | Cache of `get_card_retrievability(card)` after each review and before each daily select |
| `last_rating` | Last stored rating, so D4 and D10 can read it |
| `last_probe_type` | Last probe type used on this key, so Skill 5 can rotate it |
| `seen_in` | Item ids that produced this key. Informational. |

The Judge does not write this row. The runner does, after a valid delta.

The scheduler is built once from the settings row and never inline:

```python
scheduler = Scheduler(
    desired_retention=settings.desired_retention,  # default 0.9
    learning_steps=(),
    relearning_steps=(),
    enable_fuzzing=settings.enable_fuzzing,  # true in use, false in tests
)
```

`desired_retention` is the single retention knob: FSRS schedules against it, and D4 compares retrievability to it. Fuzzing spreads due dates in real use; tests turn it off so intervals are exact.

### 4.5 Memory delta (Skill 6 result)

```json
{
  "concept_key": "scaled_dot_product_attention",
  "rating": "good",
  "failure_reason": null,
  "observed": "Explained saturation and why scale depends on dimension."
}
```

`rating`: `again | hard | good | easy` (maps to `Rating.Again/Hard/Good/Easy`).
`failure_reason`: `null | missing_idea | partial | parroting | off_topic`.
`observed`: one sentence written by the model. Stored in the review log and shown to the learner in the result message (§8). Not used as the next lesson.

The model does not write `rating` or `failure_reason`: Python derives them from the Judge’s rubric (§8). The mapping guarantees these invariants, and the runner asserts them before any card write:

* `missing_idea` or `off_topic` → `again`.
* `partial` → `hard`.
* `parroting` → `again` or `hard`, never `good` or `easy`.
* `failure_reason: null` only with `good` or `easy`.

### 4.6 Scope

Ingest (or `add` on a non-active bite) stores the source bundle and stops in `SCOPING`. Scoping targets unscoped sources first (so adding a new PDF to an already-mapped topic scopes only the new source); when all sources are already scoped (re-scoping), it targets all sources. The runner shows the outline(s) and asks whether you want the whole document/topic or a focus. The runner reads the answer as the first of these that applies, in this order, with no model call until the last:

* **Whole document / topic.** The answer is `whole`, `whole document`, `whole topic`, or `all` (case-insensitive). Every section of every targeted source is in scope.
* **Numbers (or source-qualified tokens).** For a single targeted source, every comma- or space-separated token matches `^\d+(\.\d+)*$` (`4` expands to `4` and its descendants). For multiple targeted sources, tokens match `^s\d+(:(whole|all|\d+(\.\d+)*))?$` (for example `s1:3 s2:whole`). Matching is exact and pure Python.
* **Names.** For multiple targeted sources, a case-insensitive substring match against source titles selects those sources; otherwise a case-insensitive substring match against section `label`s selects matching sections and their descendants. One hit drafts immediately; several hits are listed back for confirmation.
* **Description.** Anything else, including a mix such as “4 and regularization” or “architecture from Attention and all of FlashAttention”. The **scope resolver** sees only the outline (`section_id` + `label`, plus `source_id` + `source_title` when targeting multiple sources; no body text) and returns `{"section_ids": [...]}` (single source) or `{"selections": [{"source_id": "...", "section_ids": [...]}]}` (multi-source). Any unknown source or section id is discarded by the runner. An empty result stays in `SCOPING` and says so.

Whatever the path, the runner expands every chosen id to include its descendants, lists the resulting sections, and states how many Cartographer calls (chunks, §4.1) mapping will make and an estimated time. It waits for a yes. When confirming a partial multi-source selection, targeted sources with no selected sections are saved as `mode: "excluded"` (`section_ids: []`) so they remain out of the route until re-scoped.

The confirmed set is stored **per source** on `sources.scope_json` (and mirrored to `items.scope_json`), always expanded:

```json
{
  "mode": "focus",
  "section_ids": ["4", "4.1", "4.2", "7", "7.1"],
  "query": "the chapters on backpropagation and regularization"
}
```

`query` is the text you typed. It is empty when `mode` is `whole`.

Cartographer runs only on `section_ids`. Text outside that set stays in the bundle. Concepts that live only in an unselected chapter are not nodes, and the route does not pull those chapters in to satisfy a dependency. An edge whose endpoint was never mapped is dropped at merge, as in §5.

`scope` can be run again later, in `SYLLABUS_ACTIVE` or `BITE_DONE` only; with a bite open it is refused until the bite is judged or the item is parked (§9). The phase does not change while the new set is proposed; the unconfirmed proposal is stored on the item as `scope_draft`. On confirmation, newly included sections are mapped with the existing DAG available to `known_keys` and merged into it by the full §5 merge, including cycle repair. When sections are dropped, a node leaves the DAG only if every entry in its `source_spans` is in a dropped section; its edges go with it, and it leaves the diagnostic queue. The item then goes to `SYLLABUS_ACTIVE`. Cards already stored for removed keys stay in the global matrix.

## 5. Skill 3 — Cartographer

**Stateless LLM.** One call per section chunk, in outline order (each call sees the keys emitted before it). Merge is Python in the runner, specified here because the skill’s output is meaningless without it.

### Input

```json
{
  "mode": "map",
  "item_id": "attn_2017",
  "title": "Attention Is All You Need",
  "section": {"section_id": "3.2", "label": "Scaled Dot-Product Attention", "chunk": 0, "text": "..."},
  "repair": null,
  "known_keys": [
    {"concept_key": "softmax", "principle": "Softmax turns scores into a distribution."}
  ],
  "matrix_keys": [
    {"concept_key": "residual_connection", "principle": "Adding the input back lets a deep stack learn a correction instead of a whole mapping."}
  ],
  "artifacts": []
}
```

`known_keys` is the principles already emitted for this item (key + principle only), so a later section can depend on an earlier idea without rereading it. It holds every key already emitted from this same section, plus up to 50 other keys of this item ranked by BM25 against the chunk text, as for `matrix_keys` below, so a long book does not grow the prompt without bound. `matrix_keys` is the global matrix (key + principle from the node that first produced the key), excluding keys already in `known_keys`, limited to the 50 whose principle and title rank highest against the chunk text under BM25 (`rank_bm25`, lowercased word tokens, no stemming). Keys with a zero score are not sent, so an unrelated chunk may get an empty list. It is vocabulary only (D21): it says which names exist, not whether the learner knows them. `artifacts` is `[]` until Enricher exists.

`mode` is `map` for the per-chunk calls, `link` for the cross-source dependency pass, and `repair` for the step 5 call. On multi-source topics, `section` also carries `source_id` and `source_title`. In `link` (run once when a topic has `> 1` scoped source and `>= 2` merged concepts), the payload carries `sources`, `concepts` (`concept_key`, `title`, `principle`, `sources`), and `existing_edges`, with no raw text; the model returns `{"edges": [{"src", "dst", "relation"}]}` for genuine cross-source prerequisite dependencies. If the `link` call fails, mapping logs a warning and continues with the chunk-merged edges. In `repair`, `repair` carries the merged node as it stands (all its teaching fields) and `missing` (for example `["visualization", "angle"]`); `section` is the chunk of the node’s first span; `known_keys` and `matrix_keys` are empty. The model adds material for that key only, without repeating what the node already has.

### Output

```json
{
  "nodes": [],
  "edges": []
}
```

Nodes and edges use §4.2 and §4.3, except that nodes carry no `source_spans`: the runner stamps them. Edges may point at a `known_keys` entry. An edge may point at a `matrix_keys` key only if this output also emits that key as a node, with its own principle from this section; otherwise the edge is dropped at merge.

### Model obligations

* Emit a node only for a load-bearing idea: a design choice, a mechanism, a tradeoff, or a dependency between ideas.
* On every node, aim for at least one example, one visualization, and two angles with different labels (§4.2). The example and the figure are there so a later bite can teach the principle from more than one direction.
* Prefer an example the source already walks through. When the source only states the claim, construct a minimal scene that makes the claim visible.
* Put numbers, dataset names, hardware, hyperparameters, and citations inside an example or in `supporting_context`, not in `principle`.
* Prefer a `concept_key` from `known_keys` or `matrix_keys` when the section states the same idea. Do not mint a near-synonym. Do not reuse a key whose principle is a different idea that happens to share a word. A later section that is the same idea should add examples, visualizations, or angles, not a second key.
* Do not emit edges that mean “this section follows the previous one.”
* Zero nodes is a valid output for a section that is only front matter, references, or tables of settings.

### Runner merge (not an LLM call)

1. Slugify each `concept_key`. Drop nodes that fail the §4.2 drop rule. Set each node’s `source_spans` to the call’s `source_id`, `source_title`, `section_id`, `label`, and `chunk`.
2. Union nodes by `concept_key`. If two chunks (in the same source or across different sources) emit the same key, keep the longer `principle`, union `source_spans` in `(source_order, section_order, chunk)` order, and concatenate `supporting_context`, `examples`, `visualizations`, and `angles` (dedupe examples by `title`, visualizations by `caption`, angles by `label`). When two angles share a label, keep the longer `body`. Cap `examples` and `visualizations` at 3, dropping the shortest.
3. Union edges. Drop edges with a missing endpoint.
4. While `networkx.find_cycle` finds a cycle, prefer dropping a `link`-origin edge before a `chunk`-origin edge; within each group drop the cycle’s edge whose `dst` has the latest `(source_order, section_order, concept_key)`. Log each drop.
5. For multi-source topics (`> 1` scoped source and `>= 2` nodes), run the single `mode: link` call, merge valid edges with `origin = "link"`, and re-run step 4 cycle breaking.
6. Check the §4.2 teaching minimums on each merged node. For each node below them, make one `mode: repair` call (see Input). Merge the result by step 2, ignoring any other key or edge it returns. Record what is still missing in `material_gaps`. The node stays either way (D13).
7. Persist the DAG on the item, and add a §4.4 row (with no card) for every key not yet in the matrix.

Each call’s validated output is cached by `(item_id, source_id, section_id, chunk, hash of chunk text)`. If a call still fails after the retry in §9, mapping stops, the item stays where it was with the confirmed scope saved, and the runner says so; confirming again reuses the cache and resumes at the failed chunk. Adding a new source to a topic reuses every cached chunk from earlier sources.

## 6. Skill 4 — Strategist

**Python.** Route, prune, unlock, and cold-start selection make no model call in this MVP. Skill 4 has no learner-facing language: Skill 5 writes every opening, including the diagnostic ones.

### Input

```json
{
  "item_id": "attn_2017",
  "nodes": [],
  "edges": [],
  "cards": [
    {
      "concept_key": "softmax",
      "mastery_probability": 0.94,
      "due": "2026-10-01T08:00:00+00:00",
      "last_rating": "good"
    }
  ],
  "diagnostic_queue": ["attention_instead_of_recurrence"],
  "desired_retention": 0.9,
  "now": "2026-09-24T08:00:00+00:00",
  "day_end": "2026-09-25T02:00:00+00:00"
}
```

`cards` is the subset of the global matrix whose keys appear in this DAG and have a card. The runner does the lookup. `day_end` is the end of the current local day (§4). `diagnostic_queue` is stored on the item (step 6).

### Python result

```json
{
  "pruned_keys": ["softmax"],
  "known": ["softmax"],
  "new_route": ["scaled_dot_product_attention", "multi_head_attention"],
  "due_reviews": [],
  "diagnostics": ["attention_instead_of_recurrence"],
  "today": {
    "kind": "diagnostic",
    "concept_key": "attention_instead_of_recurrence"
  }
}
```

Algorithm:

1. **Pruned (D4).** DAG keys that have a card. They are not offered as new material. As prerequisites, they are judged by D10 like any other key.
2. **Known (D4).** Pruned keys whose card has `last_rating` in `{good, easy}` and `mastery_probability >= desired_retention`. Reported to the learner; not used below.
3. **Due reviews.** DAG keys whose card has `due < day_end`, lowest `mastery_probability` first, then oldest `due`, then `concept_key`. The card with the lowest retrievability has decayed furthest and is the most urgent, whatever its due date.
4. **Unlocked new nodes (D10).** Nodes with no card whose every predecessor has a card with `last_rating` other than `again`.
5. **`new_route`.** Nodes with no card, in topological order (`networkx.lexicographical_topological_sort`). Tie-break: the `order` of the node’s first span, then `concept_key`.
6. **Diagnostics (D5, D6).** The queue is computed once, when the item’s DAG is first persisted: the unlocked new nodes of step 4 ranked by descendant count (`len(nx.descendants(G, node))`), ties broken by position in `new_route`, top 3, in that order. On an empty matrix these are the roots. An entry point that gates most of the graph is the most informative one to diagnose. The queue is stored on the item and never refilled. On each call, `diagnostics` is the queue entries that are still in the DAG and still have no card.
7. **`today`.** The first diagnostic, `kind: diagnostic`. Else the first due review, `kind: review`. Else the first unlocked node of `new_route`, `kind: new`. Else `today: null`. If `new_route` is empty, the runner says the session is caught up and prints the next `due` among this item’s cards. If new nodes remain but are all locked, it names the `again` prerequisites blocking them and when each is next due.

## 7. Skill 5 — Daily Bite

**Stateless LLM.** Three turns, selected by the runner. `open` starts the bite. `coach` answers a challenge, a rephrase, or a request to go deeper. `probe` is sent only after the learner runs `test`. §13 is the expected shape of this conversation.

### Input

```json
{
  "turn": "open",
  "kind": "new",
  "concept": {
    "concept_key": "scaled_dot_product_attention",
    "title": "Scaled dot-product attention",
    "principle": "...",
    "supporting_context": [],
    "examples": [],
    "visualizations": [],
    "angles": [],
    "material_gaps": []
  },
  "source_excerpt": {"section_id": "3.2", "label": "...", "text": "..."},
  "prerequisites": [
    {"concept_key": "softmax", "principle": "Softmax turns scores into a distribution."}
  ],
  "last_probe_type": null,
  "last_review": null,
  "artifacts": [],
  "transcript": []
}
```

`kind` is `diagnostic`, `new`, or `review`. `source_excerpt.text` is the chunk named by the node’s first span (at most 6_000 characters, §4.1; in multi-source topics it also includes `source_id` and `source_title`). When a concept spans multiple distinct sources in a topic, the payload also includes `source_excerpts`: up to 3 excerpts from distinct sources sharing the same 6_000-character total budget so Skill 5 can synthesize across documents. `last_review` is `null` unless `kind` is `review`; then it is `{"rating", "failure_reason", "observed"}` from the key’s latest `reviews` row. `transcript` is the prior turns of this bite (`role: bite | learner`, plus `text`). It is empty on `open`.

On `turn: coach`, the same payload includes the learner’s latest message as the last transcript entry. On `turn: probe`, the transcript is the discussion so far and the model writes the check.

### Output

`open` and `coach` return messages only:

```json
{
  "messages": ["..."]
}
```

The runner appends the fork line — `Want to keep going deeper, or start the knowledge check?` — as the last message of every `open` and `coach` turn. The model does not write it. The runner rejects an `open` or `coach` output that contains a `probe` field; a test question written into `messages` is not detectable by the runner and is caught by the evals (§10).

`probe` returns the check and nothing else to discuss:

```json
{
  "messages": ["One sentence that names the idea and hands over the question."],
  "probe": {
    "probe_type": "apply",
    "prompt": "A model uses keys four times wider than the base model and keeps the base model’s divisor. A query needs to combine information from three earlier tokens. What goes wrong, and why?",
    "expected_points": [
      {"criterion": "claim", "point": "The softmax collapses onto one of the three tokens."},
      {"criterion": "reason", "point": "Wider keys make the dot-product scores larger, and the unchanged divisor no longer offsets that."},
      {"criterion": "implication", "point": "The query cannot blend the three tokens, so the layer loses its use of more than one position."}
    ]
  }
}
```

`probe_type` is `explain | contrast | apply`. The runner stores it as the card’s `last_probe_type` after the review.

`expected_points` is the checklist the Judge grades against (§8): 2–4 entries, each tied to one rubric criterion (`claim`, `reason`, or `implication`), with at least one `claim` and one `reason`. `implication` is optional; a probe with no `implication` point is not graded on it. The runner stores the points with the probe and sends none of them before the reply is judged; afterwards the result message shows the ones that were missed (§8). The runner rejects a probe whose points break these rules.

### Model obligations

**`open` / `kind: new`.** Teach `concept.principle`. Use at least two angles, include one visualization (its `body`, plus the caption), and walk one example from setup to consequence. The second angle has to open a different door: a contrast, a failure, an analogy, or a transfer. If `material_gaps` names something missing, construct it from the principle and the excerpt. Do not ask the test question.

**`open` / `kind: diagnostic`.** The same material, shorter: the principle, one figure or one example, and one second angle. Say plainly that the learner can take the check right away if the idea is already familiar. Do not ask the test question.

**`open` / `kind: review`.** Lead with an angle other than a straight restatement of `principle`. Use the figure or the example only as a reminder. Do not ask the test question. When `last_review.rating` is `again`, teach it with the full `kind: new` material instead; when `last_review.failure_reason` is `partial` or `parroting`, spend the opening on the piece `observed` says was missing. Do not quote `observed` or mention the rating.

**`coach`.** The learner is clarifying, not being scored.

* A rephrase: say back the version they offered, name the part that matches the principle, and name the part that slipped. Offer a tighter wording and invite another try in their own words.
* A challenge: take it as a real objection. Answer from the principle. Agree when the objection holds, including when the source overclaims.
* A request to go deeper, with no new claim: bring an angle or an example not yet used in the transcript. Do not replay the opening.
* Stay on this concept. Do not preview the next node in the route.
* Do not assign a rating, a score, or “correct / incorrect”. You may say that a rephrase has the idea, or that a piece is still missing.
* If the learner asks in words to be tested, do not ask the test question. Say that the check starts when they choose it, and keep discussing. The fork line that follows names the control.
* Do not write the fork line; the runner adds it.

**`probe`.** One bridge sentence, then one question. The question is answerable from the idea. A reply that never mentions a number in the example, the figure, or the excerpt can still be a full answer. Do not ask for a token, a hyperparameter, a dataset, a citation, or the caption. Do not re-teach.

* An `apply` or `contrast` probe uses a scene that is not in the transcript and not among the node’s examples, so the answer cannot be the lesson’s walkthrough read back.
* Pick a `probe_type` different from `last_probe_type` when there is one.
* Write `expected_points` for this scene, not for the node’s examples. Each point states the idea as it applies here. None names a number, a dataset, a citation, or wording that only the lesson used.

The runner appends every outbound `messages` entry (including the fork line) and every learner `reply` to the transcript. The probe is stored only after `test`. Skill 6 sees that transcript and grades only the reply to the probe.

## 8. Skill 6 — Judge

**Hybrid.** Called only on the reply that follows `test`. Coaching replies never reach the Judge and never touch FSRS. One model call reports evidence against a rubric; Python checks that evidence and derives the rating (D8).

### Input

```json
{
  "concept": {"concept_key": "scaled_dot_product_attention", "title": "...", "principle": "..."},
  "probe": {"probe_type": "apply", "prompt": "...", "expected_points": []},
  "transcript": [{"role": "bite", "text": "..."}, {"role": "learner", "text": "..."}],
  "reply": "the answer to the probe",
  "lesson_overlap": 0.18
}
```

`transcript` is the discussion before the probe. `reply` is the only text being graded. `lesson_overlap` is computed by the runner before the call: ROUGE-L F1 between the reply and the concatenated `bite` messages of the transcript, on lowercased word tokens. It is a hint for recognizing parroting, not a verdict.

### Model output

```json
{
  "rubric": {
    "claim":       {"verdict": "yes",     "quote": "the softmax collapses onto one token"},
    "reason":      {"verdict": "partial", "quote": "because the scores get bigger"},
    "implication": {"verdict": "yes",     "quote": "so it can't blend the three"}
  },
  "transfer_quote": null,
  "parroting": false,
  "off_topic": false,
  "observed": "Named the collapse and its effect on blending; the link to width was vague."
}
```

`verdict` is `yes | partial | no | n/a`. A `yes` or `partial` carries a `quote`: a span copied from the reply that shows it. A `no` or `n/a` has `quote: null`. `n/a` is used exactly for a criterion with no expected point. `transfer_quote` is a span of the reply that carries the idea past the probe’s scene, or `null`. `parroting` is true when the reply restates lesson or coaching wording without showing the reason for this scene.

### Model obligations

* Grade each criterion against `probe.expected_points`, not against the lesson. A criterion with no expected point is `n/a`. When a criterion has several points, it is `yes` only if every point is shown, `partial` if some are, `no` if none are.
* Quote the reply exactly. Do not paraphrase inside `quote`.
* A wrong or missing illustration (the number, the dataset, the library call, the example’s setup, the figure) does not lower any verdict when the idea is present.
* Use the transcript and `lesson_overlap` to recognize wording read back from the lesson. High overlap alone is not parroting: a correct answer may reuse the lesson’s terms.
* `observed` states what was shown and, when something was missing, names it in one clause. The learner reads it. It does not coach the next lesson; Skill 5 will teach again from the principle if the card comes back.

### Runner checks and mapping (not an LLM call)

1. **Criteria.** `claim` and `reason` always have expected points (§7). A criterion with expected points that came back `n/a` becomes `no`. A criterion with no expected point is set to `n/a` whatever came back. `n/a` criteria take no part in step 3.
2. **Quotes.** Normalize the quote and the reply the same way: Unicode NFKC, curly quotes and dashes folded to ASCII, punctuation removed, whitespace collapsed, lowercased. A quote passes when it is a substring of the normalized reply, or when `rapidfuzz.fuzz.partial_ratio` between them is at least `quote_match_threshold` (settings, default 90), so a model that fixes a typo while copying does not fail the learner. A `yes` or `partial` whose quote is missing or does not pass becomes `no`. A `transfer_quote` that does not pass becomes `null`. `off_topic` is cleared when any criterion keeps a passing `yes` or `partial` quote, since a reply that shows part of the idea is on topic. Log each downgrade.
3. **Rating.** The first matching row wins. “Graded” means not `n/a`.

| Condition | `rating` | `failure_reason` |
|---|---|---|
| `off_topic` | `again` | `off_topic` |
| `claim` is `no`, and `parroting` | `again` | `parroting` |
| `claim` is `no` | `again` | `missing_idea` |
| `parroting` | `hard` | `parroting` |
| any graded criterion is `partial` or `no` | `hard` | `partial` |
| all graded `yes`, and a `transfer_quote` | `easy` | `null` |
| all graded `yes` | `good` | `null` |

4. **First check.** On a `kind: new` bite, `easy` becomes `good`. The check comes minutes after the lesson, so it shows the idea was followed, not that it will be kept. Diagnostic and review bites are not capped.
5. **Samples.** With `judge_samples` at 1, the call runs at temperature 0. With 3, each call runs at `judge_temperature` (settings, default 0.7) so the samples can differ; the runner maps each through steps 1–4 and keeps the median rating in the order `again < hard < good < easy`. The stored delta is from a sample with that rating.

The runner then builds the §4.5 delta from the mapped `rating`, `failure_reason`, and the model’s `observed`, and applies it:

```text
card, review_log = scheduler.review_card(card, Rating[rating.capitalize()], review_datetime=now_utc)
mastery_probability = scheduler.get_card_retrievability(card, now_utc)
```

`review_datetime` is timezone-aware UTC. `Rating` members are `Again`, `Hard`, `Good`, `Easy`, hence `capitalize()`. The runner writes the card row and one `reviews` row (§9).

The runner then sends the **result message**, with no further model call: `observed`; for a rating below `good`, the `point` text of each expected point whose criterion ended `partial` or `no`, under “What the check was looking for”; the next review as a whole number of days from now; and the end-of-bite question. It does not open the next concept on its own.

## 9. Runner states

The CLI is a thin FSM. Skills stay stateless.

Each item has a **phase**, and two **flags** that hide it for the rest of the local day without changing the phase: `hidden_until` (set by `snooze`) and `day_closed_until` (set by `wrap`). A flag expires at the local day boundary it names (§4). Expiry is applied lazily on the next command or `morning` run.

| Phase | Meaning | Commands on the focused item |
|---|---|---|
| `SCOPING` | Bundle stored, scope not confirmed. Cartographer has not run | A resolved, confirmed section set runs Cartographer on those sections, then merge, then goes to `SYLLABUS_ACTIVE` and sends the **mapping message**: the concept count, the concepts that already have a card (by title and key, D21), and the size of the diagnostic queue. An unresolved or unconfirmed answer stays here. `stop` goes to `STOPPED` |
| `SYLLABUS_ACTIVE` | DAG and cards available, no bite open | `today` (if the day is not closed) and `another` compute Skill 4. A non-null `today` calls Skill 5 `open` and goes to `DISCUSSING`; a null one reports “caught up” or “blocked” (§6) and stays. `another` clears `day_closed_until` first. `review <concept_key>` opens that key as `kind: review` and goes to `DISCUSSING` |
| `DISCUSSING` | A concept is open, no probe sent | `reply` calls Skill 5 `coach` and stays. `test` calls Skill 5 `probe` and goes to `AWAITING_REPLY`. `today` resends the last outbound turn |
| `AWAITING_REPLY` | The probe is pending | `reply` stores the answer on the pending row, then runs Skill 6, applies FSRS, clears the pending bite, goes to `BITE_DONE`. `test` and `today` resend the probe, or retry the Judge if an answer is stored (Skill failures, below) |
| `BITE_DONE` | Card updated, end-of-bite question asked | `another` and `review` behave as in `SYLLABUS_ACTIVE`. `wrap` sets `day_closed_until` and goes to `SYLLABUS_ACTIVE`. `today` resends the end-of-bite question. At the next local day boundary the item moves to `SYLLABUS_ACTIVE` on its own |
| `STOPPED` | `stop` was run on this item | Not selectable, not focusable with `use`. `resume <item_id>` goes to `SYLLABUS_ACTIVE` (or `SCOPING` if it was never scoped) and focuses it |

Every per-item event in every phase, for the focused item. “Refused” means no state change, no model call, and a one-line note naming the commands that do apply now, under the session line.

| Event | `SCOPING` | `SYLLABUS_ACTIVE` | `DISCUSSING` | `AWAITING_REPLY` | `BITE_DONE` |
|---|---|---|---|---|---|
| `scope` | Answer or confirm (§4.6) | Re-scope (§4.6) | Refused | Refused | Re-scope (§4.6) |
| `today` | Resend the scope question | Skill 4, then `open`; if the day is closed, say so and open nothing | Resend last turn | Retry the Judge if an answer is stored, else resend the probe | Resend the end-of-bite question |
| `reply` | Treated as `scope` | Refused | Skill 5 `coach` | Skill 6 | Refused |
| `test` | Refused | Refused | Skill 5 `probe` | Retry the Judge if an answer is stored, else resend the probe | Refused |
| `another` | Refused | Clear `day_closed_until`, Skill 4, then `open` | Refused | Refused | As in `SYLLABUS_ACTIVE` |
| `review <key>` | Refused | Open as `kind: review` if the key is a pruned node of this item, else refused | Refused | Refused | As in `SYLLABUS_ACTIVE` |
| `wrap` | Refused | Set `day_closed_until` | Refused | Refused | Set `day_closed_until`, go to `SYLLABUS_ACTIVE` |

`use`, `pause`, `snooze`, and `stop` are accepted in every phase except `STOPPED`, as below. `sessions`, `ingest`, `resume`, and `morning` do not depend on the focused item’s phase.

A `review` bite runs like any other bite: it is coached, probed on `test`, judged, and written through `review_card`. It is how a learner undoes a wrong key reuse (D21); a review that comes back `again` blocks the key’s dependents by D10.

`stop` is accepted in every phase except `STOPPED`: the pending bite, if any, is cleared with no rating.

`pause` and `snooze` are accepted in every phase except `STOPPED`. Neither changes the phase, the pending bite, or any card. Both clear `focused_item_id`. `snooze` also sets `hidden_until`. The confirmation is the last message sent with this item’s session line.

The store also has a single `focused_item_id`, which may be null.

`scope`, `reply`, `test`, `today`, `another`, `review`, `wrap`, `pause`, `snooze`, and `stop` apply only to the focused item. If none is focused, they do not run; the runner prints `sessions` instead. `another` never leaves the focused item. A different source starts only with `use <item_id>`.

`use <item_id>` sets the focus. If the previously focused item has an open bite or is in `BITE_DONE`, that item keeps its phase and its pending transcript. Nothing is rated. The next `reply` belongs to the item just named. `use` on a snoozed item clears its `hidden_until`: an explicit choice beats the snooze. `use` on a `STOPPED` item is refused with a pointer to `resume`. `ingest` focuses the new item the same way, so the scope question is about that document and the previous bite stays parked.

`morning` is what a system cron runs; in the MVP it prints to stdout. It applies flag expiry, then:

* **A focused item:** an open bite is resent as its last outbound turn; an item in `SYLLABUS_ACTIVE` with no flag runs `today`; an item still in `SCOPING` gets the scope question again; a wrapped item gets a line saying so, and nothing is opened. The turn is followed by a separate **also** message with no session line, listing the other items as in the no-focus case below. It is left out when the list is empty.
* **No focus:** a short reminder with no session line. It lists items with a parked bite (snoozed ones first, now that the snooze has expired), then items with due reviews, each with its phase and due count. On Telegram each entry is a button that runs `use` (§14). Nothing is opened. If there is nothing to list, `morning` sends nothing.

Either way, a snoozed bite is offered back on the next local day, whichever item is focused (D17).

`morning` never changes `focused_item_id`. A day with no reply leaves every route and every card unchanged. Coaching can run for as many rounds as the learner wants; none of those rounds write a card.

`stop` sets the focused item to `STOPPED` and clears the focus. Its nodes leave the selector. Cards for those `concept_key`s remain, so another session or a later `resume` still sees them. Narrowing the scope (§4.6) drops chapters inside one item. `stop` ends that item. `resume <item_id>` restores it and focuses it, parking whatever was focused.

### Skill failures

Every skill output is validated against its schema and the runner’s rules (§5, §7, §8) before any state changes. An invalid output gets one retry with the same payload plus the validation error. If the retry also fails, the command reports a short failure under the session line and changes nothing, except as follows:

* **Learner text is stored first.** A `reply` is appended to the pending transcript, or stored as the pending `answer` in `AWAITING_REPLY`, before the skill call, and it stays there if the call fails.
* **A failed Judge** leaves the item in `AWAITING_REPLY` with the answer stored and no card written. The next `today`, `test`, or `reply` retries the Judge on that stored answer. The text of a new `reply` is ignored, with a note saying the stored answer is being graded.
* **A failed open, coach, or probe** leaves the phase unchanged. After a failed open, `today` or `another` tries again. After a failed coach, `today` resends the last successful turn and the learner’s message stays in the transcript for the next `coach`. After a failed probe, `test` tries again.
* **A failed Cartographer chunk** stops mapping as in §5, with the confirmed scope kept.

Each command runs in one SQLite transaction opened with `BEGIN IMMEDIATE`, so a cron `morning` and a learner’s command never interleave. Model calls run inside it; the MVP accepts the wait.

### Commands

The command names in this spec are runner events. The runner accepts them from any adapter; the adapter owns the syntax. On the CLI each command is one process run, `prometeo <command> [args]`, and all state lives in the SQLite file between runs.

Every event except `sessions`, `ingest`, `resume`, and `morning` may carry the `bite_id` of the turn it answers. When it does and that id is no longer the item’s pending `bite_id`, the runner does nothing and replies “that bite has moved on”. Adapters with buttons always send it (§14); the CLI never does.

| Event | CLI | Argument |
|---|---|---|
| `ingest` | `prometeo ingest <path> [--topic <item_id>]` | Markdown, JSON bundle, or PDF/EPUB/DOCX (via `PROMETEO_PDF2MD`). Without `--topic`, creates a 1-source topic; with `--topic`, adds to that topic |
| `topic new` | `prometeo topic new "<title>"` | Creates an empty topic in `SCOPING` and focuses it (`prometeo topic list` aliases `sessions`) |
| `add` | `prometeo add <path> [--topic <item_id>]` | Adds a document to the focused topic (or `--topic`) |
| `sources` | `prometeo sources` | Lists sources in the focused topic with section counts and scope status |
| `remove-source` | `prometeo remove-source <source_id>` | Removes a source, pruning its exclusive nodes while keeping shared nodes and global cards |
| `scope` | `prometeo scope "<answer>"` | `whole`, section numbers, names, a description, or `yes` to confirm the listed set |
| `sessions` | `prometeo sessions` | — |
| `use` | `prometeo use <item_id>` | — |
| `today` | `prometeo today` | — |
| `reply` | `prometeo reply "<text>"` | Free text. Coaching in `DISCUSSING`, the graded answer in `AWAITING_REPLY` |
| `test` | `prometeo test` | — |
| `another`, `wrap` | `prometeo another`, `prometeo wrap` | — |
| `review` | `prometeo review <concept_key>` | A pruned concept of the focused item; the mapping message lists them |
| `pause`, `snooze` | `prometeo pause`, `prometeo snooze` | — |
| `stop` | `prometeo stop` | — |
| `resume` | `prometeo resume <item_id>` | — |
| `morning` | `prometeo morning` | — (run by cron) |

### Session line

The runner prepends this line to every outbound turn, including coaching, the probe, the scope question, and the end-of-bite question. The model does not write it.

```text
Session: Attention Is All You Need · attn_2017 · discussing
```

The third field is a label derived from the phase and flags: `stopped` for `STOPPED`; else `snoozed` or `wrapped` while that flag is set; else `caught up` in `SYLLABUS_ACTIVE` when Skill 4’s `today` is null; else the phase (`scoping`, `syllabus active`, `discussing`, `awaiting reply`, `bite done`). On an item that is not focused and has a `pending` row (an open bite, or an unanswered end-of-bite question), ` · parked` is appended, as in `discussing · parked`.

`sessions` prints the same identity for every item, plus its count of due reviews, with `focused` on exactly one row when a focus exists. A last line counts due reviews whose keys belong only to stopped items or dropped sections, so they are not silently lost; `resume` or re-scoping brings them back into a route.

### Persistence

A single SQLite file:

| Table | Holds |
|---|---|
| `settings` | Time zone, `day_rollover_hour`, scheduler parameters with `desired_retention` and `enable_fuzzing`, `judge_samples`, `judge_temperature`, `quote_match_threshold` |
| `items` | Topic metadata: title, legacy nullable `content_hash`, phase, scope/draft summary mirror, `hidden_until`, `day_closed_until`, `diagnostic_queue` |
| `sources` | Per-topic sources: `(item_id, source_id)` PK, title, `content_hash` (`UNIQUE(item_id, content_hash)`), `source_order`, per-source `scope_json`, `scope_draft_json`, `added_at` |
| `sections` | Each source’s sections, keyed by `(item_id, source_id, section_id)` |
| `chunk_outputs` | Validated Cartographer output per `(item_id, source_id, section_id, chunk, text hash)` (§5) |
| `nodes` | Nodes per item, with `source_spans` and `material_gaps` |
| `edges` | Edges per item |
| `cards` | §4.4 |
| `pending` | Per item: a `bite_id` (new for every bite), the concept, the bite `kind`, the phase (`discussing`, `probe`, or `bite_done`), the transcript, the probe once `test` has run, and the stored `answer` while the Judge has not succeeded |
| `reviews` | One row per judged bite: item, concept, probe with `expected_points`, reply, transcript, `lesson_overlap`, every rubric as returned, quote downgrades, the stored delta, the FSRS `ReviewLog`, time |
| `focus` | One row: `focused_item_id` |

## 10. Acceptance checks

These are the tests that decide whether an implementation matches the contract.

| # | Given | Expect |
|---|---|---|
| A1 | A section that is only a hyperparameter / dataset table | No schedulable node, or facts parked in `supporting_context` of a principle from another section |
| A2 | Two sections where the only link is document order | No edge between their nodes unless one idea depends on the other |
| A3 | A matrix that already has `softmax` rated `good`, retrievability 0.95 | `softmax` is in `pruned_keys` and in `known`, and the decision did not call a model |
| A4 | An empty matrix when the DAG is first built | A diagnostic queue of at most 3 roots, and `today.kind = diagnostic`. The opening is a Skill 5 `open`, not a graded ping |
| A5 | A matrix with `softmax` rated `good`, and `softmax` the DAG’s only root, when the DAG is first built | The queue holds up to 3 of the nodes `softmax` unlocks, ranked by descendant count. `softmax` is not in it |
| A6 | A `probe` turn | Probe type is explain, contrast, or apply, and the prompt does not ask for a bare fact |
| A7 | A reply that names the learning rate and misses the mechanism | `again` or `hard` with `missing_idea` or `partial` |
| A8 | A reply that misses the learning rate and explains the mechanism | `good` or `easy`, `failure_reason: null` |
| A9 | A reply that restates the lesson wording without the idea | `parroting`, rating `again` or `hard` |
| A10 | After a `good` review | `due` and `mastery_probability` change only via `review_card` / `get_card_retrievability` |
| A11 | A dependent whose prerequisite’s last rating is `again` | Dependent is not `today`, even if it is next in document order |
| A12 | A node whose principle is real but which has no example, no visualization, or only one angle | Kept. One repair call is made. Anything still missing is in `material_gaps`, and the node’s edges survive |
| A13 | A `kind: new` opening | The messages include one visualization and one worked example, they use two angles with different labels, they contain no probe, and the runner’s fork line is the last message |
| A14 | A reply that explains the principle and never mentions the example’s numbers or the figure | `good` or `easy`, `failure_reason: null` |
| A15 | A `reply` while `DISCUSSING` | Skill 5 `coach` runs. Skill 6 does not. The card is unchanged. The outbound turn ends on the runner’s fork line |
| A16 | `test` after at least one coaching reply that rephrased the idea | Skill 5 `probe` runs. The following `reply` is the only text Skill 6 grades |
| A17 | `ingest` of a multi-chapter book | The reply lists the outline and asks whole-document or focus. Cartographer is not called |
| A18 | Focus `4` on an outline that has `4`, `4.1`, `40`, `5` | Scope is `4` and `4.1`. Sections `40` and `5` are not passed to Cartographer and contribute no node |
| A19 | A description that the resolver maps to two chapters | Those chapters are shown and mapping waits for confirmation. An id the resolver returns that is not in the outline is discarded |
| A20 | An open bite and no reply until the next `morning` | The same bite is still pending. No card write. No other concept is opened |
| A21 | `snooze` during `DISCUSSING` or `AWAITING_REPLY` | Focus is cleared. The item is not offered until the next local day’s `morning` reminder. The pending concept and phase are unchanged. No card write |
| A22 | A judged bite | The runner asks for another bite or to wrap up. It does not open the next concept. `another` does. `wrap` suppresses `morning` and `today` until the next local day |
| A23 | `stop` with a bite open | That item is `STOPPED`. Its pending bite is dropped. The card is not rated. Other items are unchanged. Nothing is selected from the stopped item until `resume` |
| A24 | Two enrolled items, one focused, a `reply` | Skill 5 runs for the focused item only. The other item’s pending phase and transcript are unchanged. The outbound turn’s first line is the focused session line |
| A25 | `use` of the other item while a bite is open | The previous bite stays pending and unrated. The next `reply` is coached against the newly focused item. `morning` does not move the focus back |
| A26 | `another` while a second item is enrolled | The next concept is from the focused item’s route |
| A27 | A new concept rated `again`, then `another` a minute later | It is not in `known`, not `today`, and its dependents stay locked. Its card is due in at least a day |
| A28 | Three diagnostic roots queued, the first rated `good` | `today` on the next bite is the second root |
| A29 | Merged edges that form a cycle | Exactly one edge per cycle is dropped, the one whose `dst` is latest in outline order, and the drop is logged |
| A30 | A section longer than 6_000 characters | Cartographer receives it as several chunks; no call carries more than 6_000 characters of source text |
| A31 | Re-scoping that drops a section contributing to a node that also has a span in a kept section | The node stays. A node whose only spans are in dropped sections leaves the DAG |
| A32 | A second item whose section states an idea already in the matrix under `softmax` | Cartographer reuses `softmax`. It is pruned once it has a card, and the mapping message lists it as already met |
| A33 | A `probe` turn of type `apply` or `contrast` | The scene is not one of the node’s examples and does not appear in the transcript. The type differs from `last_probe_type` when one exists |
| A34 | `pause` during `DISCUSSING`, then `use` of the same item | Focus is cleared, then restored. Phase, transcript, and card are unchanged. `today` resends the last outbound turn |
| A35 | No focused item, and free text arrives on Telegram | The runner is not called. The text goes to the host agent |
| A36 | `morning` with no focus, one snoozed item with a parked bite, one item with due reviews | One reminder listing both, snoozed first. Focus stays null. No skill is called |
| A37 | An event carrying a `bite_id` that is no longer that item’s pending bite | Ignored with a short “that bite has moved on” note. No state changes and no skill runs |
| A38 | Free text asking to be tested while `DISCUSSING` | Skill 5 `coach` runs, not `probe`. No probe is stored. The turn ends on the fork line |
| A39 | A rubric whose `yes` quote does not appear in the reply | That criterion is treated as `no` before mapping, and the downgrade is logged |
| A40 | Each row of the §8 mapping table, as a fixed rubric | The stated `rating` and `failure_reason`, with no model call |
| A41 | `judge_samples = 3`, with sampled ratings `good`, `hard`, `good` | Stored rating `good`. With `good`, `hard`, `again`, stored rating `hard` |
| A42 | A `probe` output | 2–4 `expected_points`, at least one `claim` and one `reason`. None of them appears in any outbound message before the reply is judged |
| A43 | A matrix of 1_000 keys and a chunk that mentions `softmax` | `matrix_keys` has at most 50 entries, includes `softmax`, and contains no key with a zero BM25 score |
| A44 | An empty matrix and a DAG with four roots whose descendant counts are 1, 6, 0, 3 | The diagnostic queue is the roots with 6, 3, and 1 descendants, in that order |
| A45 | Two due reviews: one overdue by 10 days at retrievability 0.80, one overdue by 2 days at 0.60 | `today` is the second one |
| A46 | A rubric quote with `can’t` and a reply with `can't`, or a quote that fixes one typo in the reply | The quote passes. No downgrade |
| A47 | A probe with `claim` and `reason` points and no `implication` point; a rubric with both `yes` | `implication` is `n/a`, rating `good` on a review bite, `failure_reason: null` |
| A48 | `day_rollover_hour` 4, a card due at 14:00 local, `morning` at 08:00 the same day | The card is a due review. A `wrap` at 00:30 closes the day that ends at 04:00, not the next one |
| A49 | Item A snoozed with a parked bite, item B focused, the next local day’s `morning` | B’s turn is sent, then an also message that lists A first. Focus stays on B |
| A50 | `scope` during `DISCUSSING` or `AWAITING_REPLY` | Refused. Phase, transcript, and DAG unchanged |
| A51 | The Judge call fails twice after a `reply` in `AWAITING_REPLY` | Phase stays `AWAITING_REPLY`, the answer is stored, no card is written. The next `today` grades that stored answer |
| A52 | The scope answer “4 and regularization” | Goes to the scope resolver. The expanded sections are listed with the call count, and mapping waits for a yes |
| A53 | A prerequisite whose last rating is `hard` | Its new dependents are unlocked |
| A54 | A `kind: new` bite whose rubric is all `yes` with a passing `transfer_quote` | Rating `good`, not `easy`. The same rubric on a review bite gives `easy` |
| A55 | A `transfer_quote` that is not in the reply, with all criteria `yes` | Rating `good`, and the downgrade is logged |
| A56 | `off_topic: true` with a passing `yes` quote on `claim` | `off_topic` is cleared; the rating follows the rest of the table |
| A57 | `review <concept_key>` on a key this item pruned because another item carded it | A `kind: review` bite opens from this item’s node. Its judged reply goes through `review_card` on the global card |
| A58 | An item whose remaining new nodes are all locked behind an `again` prerequisite, and no due reviews | `today` is null. The runner names the blocking key and its next due, and does not say “caught up” |
| A59 | A judged bite rated `hard` with the `reason` criterion `partial` | The result message has `observed`, the `reason` point under “What the check was looking for”, the days to the next review, and the end-of-bite question |
| A60 | A markdown file with text before its first heading, a `###` directly under a `#`, and a `#` line inside a code fence | Section `0` “Front matter”, the `###` is `1.1`, and the fenced line is not a heading |
| T1 | Topic created with `topic new`, two sources added in reverse dependency order (`FlashAttention` then `Attention`), then `scope whole` | Both sources map; one `mode: link` call adds the cross-source prerequisite edge; `today` opens `scaled_attention` before `flash_attention` |
| T2 | Multi-source scope `s1:2 s2:1` vs natural-language description | Qualified tokens resolve in pure Python with zero LLM calls; descriptions send `(source_id, source_title, section_id, label)` to the scope skill and expand `selections` |
| T3 | Adding a second PDF to an already-mapped topic | Only the new source enters scoping; confirming maps only the new source's chunks (zero new calls for cached source 1 chunks) and coalesces shared concepts with spans from both sources |
| T4 | Adding a source during `DISCUSSING` or `QUIZZING` | Source is staged unscoped; phase, pending bite/quiz, and DAG are unchanged until the learner finishes and runs `scope` |
| T5 | `remove-source s1` on a 2-source topic with shared and exclusive concepts | Exclusive `s1` nodes leave the DAG; shared nodes survive with `s1` spans stripped; global FSRS cards remain intact |
| T6 | Duplicate document added to the same topic vs a different topic | Blocked within the same topic; allowed in a different topic; legacy single-source SQLite DBs migrate cleanly on open |

A35 is an adapter check and runs when the Telegram adapter is built (§14).

### How the model checks pass

A3–A5, A10–A12, A15–A31, A34, A36, A37, A39–A41, and A43–A60 are deterministic and run as unit tests with stubbed skills. A1, A2, A6–A9, A13, A14, A32, A33, A38, and A42 depend on model behavior. They run on a fixed fixture set (hand-written nodes and replies, plus two real sources), five runs per fixture, and pass at 4 of 5. Schema and runner-side constraints are checked in code; the judgment parts (“no bare fact”, “two distinct angles”, “scene not in the transcript”) are graded by a rubric prompt on a different model from the one under test.

## 11. Suggested build order

1. Types, SQLite, markdown ingest adapter with chunking, merge + cycle repair + topo + prune with no LLM (fixtures as DAG input).
2. Skill 6 and the FSRS write path, with fixture lessons.
3. Skill 5 (`open`, `coach`, `probe`), against the worked session in §13.
4. Skill 3, the per-chunk loop, and the repair call.
5. CLI: `ingest`, `scope`, `sessions`, `use`, `today`, `reply`, `test`, `another`, `review`, `wrap`, `pause`, `snooze`, `stop`, `resume`, `morning`.
6. Later, outside the MVP: the Telegram adapter per §14, against the same runner.

Skills 5 and 6 can be tried on a hand-written node before Cartographer is trustworthy. That is the shortest path to using a source you already care about: write or fix the DAG for that source, then run the daily loop for real.

## 12. Open points

Small enough to leave as defaults unless you object.

* **Chunk and excerpt size 6_000 characters.** Arbitrary. Per-chunk calls make this a cost cap, not a correctness cap.
* **`matrix_keys` top 50 by BM25.** Keeps Cartographer’s prompt bounded once the matrix is large. The number is arbitrary; raise it if A32-style reuse misses keys that were in the matrix but ranked below the cut.
* **Judge samples.** `judge_samples` in settings defaults to 1, at temperature 0. If the evals show the same reply flipping between ratings across prompt or model changes, set it to 3, which samples at `judge_temperature` and keeps the median (§8).
* **Quote match threshold 90.** Arbitrary. Lower it if A46-style quotes still fail on real replies; raise it if the evals show quotes passing that the reply does not support.
* **`day_rollover_hour` 4.** The usual spaced-repetition default. A learner who studies late at night can move it.
* **First-check cap.** `easy` on a `kind: new` bite is stored as `good` (§8). If the evals show learners over-reviewing ideas they plainly own, drop the cap.
* **How many coaching rounds** is up to the learner. There is no cap in the MVP. A later version can nudge toward the check when a session runs long.
* **Diagnostic answers** create the FSRS card only after `test`, same as any other concept. A later version may let an `easy` on a diagnostic root skip its direct dependents; the MVP does not.
* **`fsrs` version.** Pin it before implementation and confirm the card serializer names (§4.4), the `enable_fuzzing` argument, and that empty `learning_steps` sends a new card straight to the Review state with an interval of at least one day (A27).

## 13. Worked session

This is the learning we expect, on *Attention Is All You Need*. It is the acceptance picture for Skill 5, not a fixture to memorize. The principle stays the thing that will be judged. The example, the figure, and the angles are how the conversation teaches it.

Two ideas are in play. **Attention instead of recurrence** is the root. **Scaled dot-product** depends on it. The session below is a first morning on scaling, after the root has already been rated `good`. A cold start on the root is shorter (§7), then coaching, then `test` only when asked.

### Opening (`turn: open`, `kind: new`)

The first line is the runner’s, not the lesson, and so is the last:

> Session: Attention Is All You Need · attn_2017 · discussing
>
> The score for a query and a key is their dot product. Each extra dimension adds another product, so a typical score grows with the key dimension. Softmax on large scores turns into a one-hot: almost all the weight sits on a single value, and the gradient through that softmax is nearly dead. Dividing by \(\sqrt{d_k}\) puts the scores back where several values can still share the weight.
>
> **Figure — the same scores, before and after scaling**
>
> ```
> unscaled softmax:  one bar near 1, the rest near 0
> scaled softmax:    several bars share the weight
> ```
>
> **Example.** One query attends over a short sequence. The key dimension doubles and the divisor is left unchanged. The scores grow, the softmax collapses onto the single largest score, and the other positions drop out of the lookup. The base model uses \(d_k = 64\), so the divisor is 8. That 8 is the illustration. The idea is that the scale has to track the dimension, or the lookup stops being a lookup.
>
> **Another way in.** Without the scale, the layer that was supposed to let every position see the whole sequence becomes a pointer at one token. The rest of the sequence is present in the keys and invisible in the weights.
>
> Want to keep going deeper, or start the knowledge check?

No probe in this message. The runner is in `DISCUSSING`. FSRS is untouched.

### Coaching — a challenge (`reply`)

Learner:

> Isn’t this just a numerical trick? If I use a smaller learning rate, or layer norm, the saturated softmax should be fine. Why bake the scale into the definition of attention?

Bite:

> The scale is doing a different job from the learning rate or the norm. The learning rate changes how far a step moves. Layer norm rescales activations. Neither one changes the fact that, before any parameter update, the dot product of two long vectors is already a large number, and the softmax of those numbers is already a pointer.
>
> Your objection holds for a different failure: a softmax that saturates because training blew up. This one saturates on a single forward pass, with fresh weights, just because the keys got wider. The scale is there so the lookup is well behaved at width \(d_k\), not so that training is gentler.
>
> If you want a sharper version of your own point: the scale would be unnecessary if the scores were computed in a way that did not grow with dimension. Dot products are not that way.
>
> Want to keep going deeper, or start the knowledge check?

Still `DISCUSSING`. The challenge was answered, and the part that was right (saturation during training is a real, different problem) was conceded. No rating.

### Coaching — a rephrase (`reply`)

Learner:

> So the divisor is there because a wider key makes the match scores louder, and louder scores make softmax pick a single winner. The scale turns the volume back down so more than one position can still get some of the weight.

Bite:

> That has the idea. “Wider key, louder scores, softmax picks one winner” is the mechanism, and “more than one position keeps some weight” is why the paper bothers.
>
> The piece to keep attached: it is not a general volume knob. The loudness comes from summing one product per dimension, so the divisor has to grow with the dimension. A fixed constant would only be right for one width.
>
> Try one tighter sentence in your own words if you want.
>
> Want to keep going deeper, or start the knowledge check?

### Going deeper (`reply` with no new claim, or an explicit “go deeper”)

> Take the same lookup and change the cost, not the width. Attention here spends a quadratic pass over the sequence so that any query can see any key in one step. That only helps if the weights stay spread enough to use those keys. A collapsed softmax pays the quadratic cost and then ignores almost every position it just scored. The scale is what keeps the expensive lookup from throwing the sequence away.
>
> Want to keep going deeper, or start the knowledge check?

This uses the transfer angle (path length versus a dead softmax). It does not replay the bar chart.

### Knowledge check (`test`, then `reply`)

The learner runs `test`. Skill 5 `probe`, with a scene that was not in the lesson:

> The idea on the table is why the dot-product scores are scaled before the softmax.
>
> **Probe.** A model uses keys four times wider than the base model and keeps the base model’s divisor. A query needs to combine information from three earlier tokens. What goes wrong, and why?

The next `reply` is the only text Skill 6 grades. A strong answer never mentions 64, 256, or the bars: the wider keys make the scores larger, the softmax collapses onto one of the three tokens, so the query cannot blend them, and the layer loses the ability to use more than one position at a time. That is `good`. Saying only that the divisor should be 16, and stopping there, is `missing_idea`.

A rephrase from the coaching transcript is not the answer. If the probe reply only repeats “wider keys make louder scores” with nothing about the three tokens failing to blend, that is `partial`.

### The root opening

This is the root taught as `kind: new` (for example, a root that did not make the diagnostic queue’s top 3, or one added by a later re-scope). Same rules: example, figure, two angles, the runner’s fork line, no probe. As a cold-start `kind: diagnostic` it keeps the first paragraph and the figure, drops the long example, and says the check can be taken now.

> Recurrence reads a sequence left to right. The state at position \(t\) is the only door into position \(t{+}1\), so a dependency between the first token and the last one has to survive every step in between. This paper drops that chain. Each position asks the whole sequence a question, in the same step as every other position, and the answer comes back as a weighted mix of values.
>
> **Figure — where a distant token still has to travel**
>
> ```
> recurrent:   t1 → t2 → … → t200    the link is carried, step by step
> attention:   t1 ←────────→ t200    the link is a lookup, in this layer
> ```
>
> **Example.** A pronoun near the end of a paragraph refers to a noun in the first sentence, about 200 tokens earlier. In one attention layer the last position uses the first as a key and reads its value directly. In a recurrent layer that noun has to still be inside the state after every intervening word.
>
> **The trade.** Any two positions can meet in one step, and those steps run together. The cost grows with the square of the length. A paragraph of thousands of tokens pays that square. Convolution declines the same bet from the other side: a kernel only sees a window, and distant tokens meet only after enough layers stack up.
>
> Want to keep going deeper, or start the knowledge check?

A challenge worth coaching here is “a deep stack of convolutions also connects distant tokens.” The reply agrees that enough layers can build a long path, and holds the actual difference: attention makes that path length one, and pays quadratic cost for it. The probe, when they ask for the check, uses a scene outside the lesson — for example, a translation where a verb at the end of a German clause has to agree with a subject at its start — and asks why one layer connects them and what was given up for a document of thousands of tokens. Remembering “200” is not the point.

## 14. Telegram adapter notes

Not built in this MVP (§2). This section fixes how the adapter maps onto the runner, so the runner’s events and rules do not change when it is built.

### Command names

Prometeo runs as a skill inside a host agent (OpenClaw or Grokbot) and shares its bot and command menu. Generic names such as `/pause` or `/stop` would collide with the host’s commands and say nothing about what they stop. Every Prometeo command on Telegram therefore carries the `prometeo_` prefix. Underscores, not a space, because Telegram makes `/word_word` in a message tappable and offers it in autocomplete; in `/prometeo pause` only `/prometeo` would be tappable. Telegram allows `a–z`, `0–9`, and `_`, up to 32 characters.

| Runner event | Telegram |
|---|---|
| `ingest` | Send a document, or `/prometeo_ingest <url>` |
| `scope` | Free text while the focused item is `scoping`, plus `[Whole document]`, `[Map these]`, `[Change]` buttons |
| `sessions` | `/prometeo_sessions` |
| `use` | A session button in `/prometeo_sessions` or the morning reminder |
| `today` | `/prometeo_today` (the morning cron sends the same thing unprompted) |
| `reply` | Free text while the focused item is `discussing` or `awaiting reply`; `[Go deeper]` sends a no-claim reply |
| `test` | `[Start check]`, or `/prometeo_test` |
| `another`, `wrap` | `[Another]`, `[Wrap up]` under the end-of-bite question |
| `review` | A `[Review: <title>]` button per already-met concept under the mapping message |
| `pause` | `/prometeo_pause` |
| `snooze` | `/prometeo_snooze` |
| `stop` | `/prometeo_stop`, then a `[Yes, stop this book]` confirmation |
| `resume` | `/prometeo_resume`, which lists stopped items as buttons |

Only `/prometeo_sessions`, `/prometeo_today`, `/prometeo_pause`, and `/prometeo_snooze` are registered in the bot’s command menu. The rest are reached through buttons, so the host’s menu stays short.

The CLI needs no prefix: the program name, `prometeo`, already namespaces it.

### Adapter rules

* **Free text goes by focus, then by phase.** With a focused item, free text is that item’s `scope` answer or `reply`, by phase; the runner decides, with no model call. With no focused item, free text is not sent to the runner at all: it goes to the host agent (D20). Replying to an older message of another session does not route there; only `use` changes focus.
* **Stale buttons.** Every button’s callback data carries the event, the `item_id`, and the `bite_id` of the pending bite it was sent with (or none, for session buttons). The adapter passes the `bite_id` with the event; the runner drops a stale one and answers “that bite has moved on” (§9, Commands). Callback data is capped at 64 bytes, so `item_id` stays within 32 characters (§4.1) and `bite_id` should be short.
* **Long turns.** Telegram caps a message at 4_096 characters. A long turn is split at paragraph boundaries into several messages. The session line goes on the first, the buttons on the last. ASCII figures go in monospace blocks and are never split.
* **The fork line** is followed by `[Go deeper]` and `[Start check]`. The end-of-bite question is followed by `[Another]` and `[Wrap up]`.

### Example: first bite on a new source

Buttons are shown in `[brackets]` under the message they belong to. Lesson text is shortened.

```text
You:       📎 attention.pdf

Prometeo:  Session: Attention Is All You Need · attn_2017 · scoping
           7 top-level sections, 18 sections in total:
           1 Introduction · 2 Background · 3 Model Architecture (3.1–3.5)
           4 Why Self-Attention · 5 Training · 6 Results · 7 Conclusion
           Whole document, or tell me a focus (numbers, names, or a description).
           [Whole document]

You:       the architecture and why they chose self-attention

Prometeo:  Session: Attention Is All You Need · attn_2017 · scoping
           I'd map: 3 Model Architecture (3.1–3.5), 4 Why Self-Attention.
           That is 7 sections, 8 mapping calls.
           [Map these]  [Change]

You:       (taps Map these)

Prometeo:  Session: Attention Is All You Need · attn_2017 · syllabus active
           Mapped 9 concepts. This is new ground, so I'll start with 3 root ideas.
           First one tomorrow morning, or now with /prometeo_today.

── next morning, sent by the cron ──

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           Recurrence reads a sequence left to right. The state at t is the
           only door into t+1 …

           recurrent:   t1 → t2 → … → t200
           attention:   t1 ←────────→ t200

           If this is already familiar, you can take the check right away.
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]

You:       isn't a deep stack of convolutions just as good at long range?

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           Enough layers do build a long path. The difference is that
           attention makes that path length one, and pays for it …
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]

You:       ok test me

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           Happy to check it whenever you choose to start it; until then,
           what you write stays discussion.
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]

You:       (taps Start check)

Prometeo:  Session: Attention Is All You Need · attn_2017 · awaiting reply
           The idea on the table is why attention replaces recurrence.
           Probe: in a German clause the verb at the end must agree with the
           subject at the start. Why can one attention layer connect them,
           and what does that cost on a document of thousands of tokens?

You:       one layer lets the verb look up the subject directly, path length
           one. but every position scores every other, so cost grows with the
           square of the length

Prometeo:  Session: Attention Is All You Need · attn_2017 · bite done
           You reconstructed it: direct lookup, and the quadratic price.
           Next review in 2 days.
           Another bite in this session, or wrap it up for today?
           [Another]  [Wrap up]
```

“ok test me” is free text, so it is coaching (D15, A38). Only the tap starts the check.

### Example: switching sessions

```text
You:       📎 deep_learning_book.pdf

Prometeo:  Session: Deep Learning · dl_book · scoping
           20 top-level sections, 214 sections in total …
           Whole document, or tell me a focus.
           [Whole document]

You:       /prometeo_sessions

Prometeo:  attn_2017   Attention Is All You Need   bite done · parked   0 due
           dl_book     Deep Learning               scoping              ← focused
           [attn_2017]  [dl_book]

You:       (taps attn_2017)

Prometeo:  Session: Attention Is All You Need · attn_2017 · bite done
           Another bite in this session, or wrap it up for today?
           [Another]  [Wrap up]

You:       (taps Wrap up)

Prometeo:  Session: Attention Is All You Need · attn_2017 · wrapped
           Closed for today. Other sessions: dl_book (scoping).
           [dl_book]
```

Ingesting the second book focused it and parked the first. `use` brought back the parked end-of-bite question unchanged.

### Example: pausing to use the agent for something else

```text
Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           … so the scale has to track the dimension.
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]

You:       /prometeo_pause

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing · parked
           Parked where you left it, no check recorded. Messages go to the
           assistant until you come back.
           [attn_2017]

You:       book a table for two at 8 near the office

Agent:     (normal assistant answer; Prometeo is not called)

You:       (taps attn_2017 an hour later)

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           … so the scale has to track the dimension.
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]
```

### Example: snoozing until tomorrow

```text
You:       /prometeo_snooze

Prometeo:  Session: Attention Is All You Need · attn_2017 · snoozed · parked
           Parked, no check recorded. I'll offer it back tomorrow morning.
           Messages go to the assistant until then.

You:       summarize the thread I forwarded from Marco and draft a reply

Agent:     (normal assistant answer)

── next morning, sent by the cron ──

Prometeo:  Good morning. Parked from yesterday:
           Attention Is All You Need · discussing · parked
           Also enrolled: Deep Learning · syllabus active · 2 due
           [attn_2017]  [dl_book]

You:       (taps attn_2017)

Prometeo:  Session: Attention Is All You Need · attn_2017 · discussing
           … so the scale has to track the dimension.
           Want to keep going deeper, or start the knowledge check?
           [Go deeper]  [Start check]
```

The reminder has no session line because nothing is focused, and it opens nothing (A36). Ignoring it leaves every bite parked.

### Example: a stale button

```text
You:       (taps [Start check] under yesterday's opening, after that bite
           was already judged)

Prometeo:  That bite has moved on. /prometeo_sessions shows where things are.
```

### Example: stopping and resuming a book

```text
You:       /prometeo_stop

Prometeo:  Session: Deep Learning · dl_book · syllabus active
           Stop programmed learning for this book? What you've already learned
           stays in your memory record.
           [Yes, stop this book]  [Cancel]

You:       (taps Yes, stop this book)

Prometeo:  Session: Deep Learning · dl_book · stopped
           Stopped. Messages go to the assistant. /prometeo_resume brings it back.

── weeks later ──

You:       /prometeo_resume

Prometeo:  Stopped sources:
           [dl_book · Deep Learning]

You:       (taps dl_book · Deep Learning)

Prometeo:  Session: Deep Learning · dl_book · syllabus active
           Back on the route. /prometeo_today for the next idea.
```
