# Prometeo: System Architecture & Context Document

**To:** Implementers (context for a later implementation prompt)
**From:** Lead Architect
**Subject:** Active learning agent for any learner — kernel architecture (first topic profiles: AI and AV applied research)

This document is an architectural overview. It is not an implementation prompt and it does not define skill IO schemas. Those belong in a later implementation prompt.

### 1. The Mission

Prometeo is an autonomous, stateful learning agent. It helps a learner **understand and master ideas** in material they care about — a paper, a book, notes, slides, or another document. It is not a stateless summarizer, and it is not an automated flashcard mill. It is asynchronous and human-in-the-loop, driven by spaced repetition, knowledge tracing, and Socratic scaffolding.

The pedagogical kernel is domain-agnostic. Domain specificity lives in **profiles** on Radar and Enricher (sources and artifact fetchers). The first version supports **AI and AV applied research** as topic profiles. Other profiles come later. A learner does not need a matching profile to study: Radar and Enricher are optional.

When a profile *does* apply (for example an AI/AV paper with code and model cards), the system can connect a design principle to a real implementation. That is context for understanding, not a license to drill CUDA versions, hyperparameters, or other anecdotal residue.

### 2. Pedagogical Contract: Principles over trivia

The product succeeds if the learner can **explain, transfer, and apply key design principles**. It fails if it becomes a detail repeater.

* **Unit of learning:** A schedulable node is a concept or design idea (why this architecture, what problem it solves, what it trades off, what depends on what). It is not a cloze fact, a number, a citation, or a one-off experimental setting.
* **Not flashcards:** The UI can send **long-form** lessons, worked examples, and Socratic probes. Message size is not capped to card-shaped Q&A. FSRS schedules *concepts*; it does not dictate that the payload is a flashcard.
* **Details are illustration, never the target:** Concrete facts (hardware, hyperparameters, dataset names, line-level APIs) may appear in a bite to make a principle tangible. The learner is not asked to memorize them. The Judge does not fail someone for missing them.
* **Cartographer is the first filter:** If a node would only ever be tested as recall of trivia, it must not enter the DAG. Supporting facts may hang on a concept as non-schedulable context. Chapters and artifacts feed *meaning*; they are not a checklist to encode.
* **Judge scores understanding:** Competence means the learner can reconstruct the idea, the rationale, and the implications. Paraphrase of a sentence from the source is not mastery.

Automated flashcard pipelines fail by filling the deck with high-specificity, low-transfer items. Prometeo must not reproduce that failure mode just because FSRS is in the stack.

### 3. Architecture Overview: The Orchestrator Pattern

The system is built around a central, deterministic **Orchestrator (Finite State Machine)**. The Orchestrator handles event webhooks, cron jobs, and database reads/writes. Skills are isolated, stateless components the Orchestrator calls. Skills 1 and 2 are optional. Skills 3–6 are the learning loop.

* **The Orchestrator (Python FSM):** The backbone. It is **not** an LLM. It is a strict Python event loop (or workflow engine) that listens for triggers and transitions the user's `SystemState`. State never lives in a prompt.
* **Intent adapter (thin LLM on the UI port):** Maps free-text plus an attachment or URL to **FSM events** (for example `INGEST_DOCUMENT`, skip Radar). It must not choose the next state, invoke skills, walk the graph, or update FSRS. Explicit UI (command + file, buttons) can emit the same events without an LLM. The adapter is sugar, not the backbone.
* **Scope resolver (thin LLM on the UI port, same limits):** When the learner describes a focus in words ("the chapters on regularization"), it maps that description to section ids from the outline. The Orchestrator lists the result and waits for confirmation before anything is mapped.
* **Programmatic ingest (Orchestrator, always on the direct-ingest path):** Bytes or a locator → text + outline (pages, TOC, chapters, slides). No profile. Not an LLM skill. Cartographer never receives a raw undifferentiated blob.
* **Skill 1 (Radar):** Optional. Discovers and triages candidate items (cron). Profiles select specialized sources per topic. Detail is out of this overview.
* **Skill 2 (Enricher):** Optional. Runs on select when a profile applies and the user has not skipped hydration. Programmatically fetches profile-specific artifacts (for AI/AV: repos, model cards, technical notes). Artifacts inform *how a principle is realized*; they are not a source of trivia nodes. **[Stateless Python/API Task]**
* **Skill 3 (Cartographer):** Builds a Knowledge Dependency Graph (DAG) of **principles and concepts** from the ingest outline, source text, and any enrichment artifacts. Optional `source_span` (chapter/section) on nodes. Edges are **dependencies**, not chapter order. Drop anecdotal detail; keep load-bearing ideas. **[Stateless LLM Task]**
* **Skill 4 (Strategist):** Cross-references the DAG with persistent memory. Prunes concepts the learner has already met, selects a few entry-point concepts as diagnostics when an item is first mapped, calculates a topological route. The diagnostic lessons themselves are written by Skill 5. **[Python Task]**
* **Skill 5 (Daily Bite):** Teaches the day's concept as a Socratic lesson of whatever length the idea needs, grounded in the source span and optional artifacts as illustration, then coaches the learner through challenges and rephrasings. When the learner asks for the check, it sends a probe of understanding (explain, contrast, apply), not a request to regurgitate a detail. **[Stateless LLM Task]**
* **Skill 6 (Judge):** Evaluates whether the reply shows grasp of the principle. The model reports evidence against a rubric; Python checks it and derives the memory delta. Trivia misses do not count as failure; fluent parroting without the idea does not count as success. **[Hybrid LLM + Python Task]**

**Profiles:** Radar and Enricher support specialized profiles and sources for topics. Cartographer, Strategist, Daily Bite, and Judge are not profiled in this version; they *are* bound by the pedagogical contract above. The initial profiles are AI and AV applied research.

### 4. Hexagonal Architecture (Ports and Adapters)

The Orchestrator and core business logic are decoupled from model vendors and messaging surfaces. Python Abstract Base Classes define ports for LLM backends and interaction UIs.

**A. The LLM Backend Port:**
The LLM engine is swappable at runtime via configuration.

* **First adapters:** `OpenclawBackend` and `GrokbotBackend`.
* **Port:** `generate_text` and `generate_json` (strict JSON schema enforcement).

**B. The Interaction UI Port:**
Messaging surfaces can change without altering the Orchestrator's event loop.

* **First adapters:** `TelegramUI` and `GrokbotUX`.
* **Port:** `send_message` and `send_interactive_ping`.
* The intent adapter sits on this port. It emits Orchestrator events; it does not replace the FSM.
* Bites may be multi-message or long-form. The port must not assume card-sized payloads.

### 5. The Prime Directive: Programmatic Over Prompting

Do not use the LLM for tasks that computer science has already solved.

* **Control flow:** The Orchestrator FSM owns state transitions. The intent adapter only classifies user intent into events.
* **Structure extraction:** Do not use the LLM to guess chapter boundaries or slide order; ingest parses the file/TOC.
* **Artifact gathering:** Do not use the LLM to guess repositories or sources; use APIs inside Skill 2 when a profile applies.
* **State management:** Orchestrator only (Postgres/SQLite).
* **Graph traversal:** Do not use the LLM to sort the syllabus; use `networkx.topological_sort` in the Orchestrator / Skill 4.
* **Memory decay:** Do not use the LLM to calculate memory drift; use the official Python port of the Free Spaced Repetition Scheduler (`py-fsrs`). FSRS operates on concept ids from the DAG (principles), not on generated flashcard text.
* **Competency mapping:** Do not use the LLM to guess what the user knows; use dictionary intersection between the item DAG and the user competency matrix.

### 6. Named Kernel Data (schemas elsewhere)

Three stores flow through the Orchestrator. Exact IO contracts are not part of this overview.

* **Ingested item + optional rich context:** Outline and text always; profile artifacts only if Skill 2 ran.
* **Concept DAG:** Schedulable nodes are principles/ideas (not chapters, not trivia). Dependency edges. Optional `source_span`. Optional non-schedulable supporting context on a node. Identity is the item, not “a paper.”
* **User competency matrix (global DB):** `mastery_probability` and FSRS parameters for every *concept* the user has met, across items.

### 7. Execution Flow Examples

**A. Direct ingest (Radar and Enricher skipped)**

1. Learner sends a document or locator (book, paper, notes, slides) via the UI.
2. Intent adapter (or explicit UI) emits `INGEST_DOCUMENT`. Orchestrator does not enter Radar.
3. Orchestrator ingest builds text + outline and enters `SCOPING`: the learner chooses the whole document or a focus, and confirms it.
4. Orchestrator calls **Skill 3 (Cartographer)** on the confirmed sections only, to extract principles, not a detail dump.
5. **Skill 4 (Strategist)** prunes and routes; state becomes `SYLLABUS_ACTIVE`.

**B. Select / hydrate (profile applies)**

1. Learner selects an item (or sends a locator that matches an active profile, e.g. AI/AV paper).
2. Orchestrator may call **Skill 2 (Enricher)** for profile artifacts, then **Skill 3** with outline + text + artifacts, then **Skill 4**. Cartographer still emits principles; implementation artifacts only ground those principles.

**C. Daily loop (same for every path once a syllabus exists)**

1. Cron (e.g. 08:00): Orchestrator takes today's concept, calls **Skill 5 (Daily Bite)** for a principle-focused lesson, sends it through the UI port (long-form allowed), state `DISCUSSING`. Learner replies are coaching and are never graded.
2. When the learner asks for the check, Skill 5 sends the probe, state `AWAITING_REPLY`. The next reply goes to **Skill 6 (Judge)** on understanding of the idea.
3. Orchestrator applies the memory delta with `py-fsrs`, sends the result, and enters `BITE_DONE`: the learner asks for another bite or wraps up for the day. Wrapping returns to `SYLLABUS_ACTIVE`.

Each source is its own session. Several can be enrolled; one is focused at a time, and a learner can park, snooze, or stop a session without grading anything (`STOPPED` ends programmed learning for that source; its cards stay in the matrix).

Radar discovery (Skill 1) is a separate, optional entry that feeds selection; it is not required to use the learning loop.
