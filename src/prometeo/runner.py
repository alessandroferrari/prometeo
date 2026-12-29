"""CLI finite-state machine for the learning loop."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path

from fsrs import Card, Rating, Scheduler

from prometeo import graph, quiz_map, scope as scope_mod
from prometeo.graph import Edge, Node
from prometeo.ingest import load_bundle
from prometeo.mapper import Mapper
from prometeo.skills import (
    SkillFailure,
    call_skill,
    validate_check_understanding,
    validate_open_coach,
    validate_quiz,
    validate_scope,
)
from prometeo.store import Store
from prometeo.strategist import CardView, select
from prometeo.textutil import (
    CHUNK_LIMIT,
    END_QUESTION,
    FORK_LINE,
    brief_description,
    chunk_text,
    content_hash,
    extract_key_terms,
    item_id_base,
)
from prometeo.timeutil import day_end, iso

PHASE_LABEL = {
    "SCOPING": "scoping",
    "SYLLABUS_ACTIVE": "syllabus active",
    "DISCUSSING": "discussing",
    "QUIZZING": "quizzing",
    "CHECKING": "checking",
    "AWAITING_REPLY": "awaiting reply",
    "BITE_DONE": "bite done",
    "STOPPED": "stopped",
}

APPLIES = {
    "SCOPING": "scope, today, bites, pause, snooze, stop",
    "SYLLABUS_ACTIVE": "today, another, quiz, bites, refresh, check, review, scope, wrap, pause, snooze, stop",
    "DISCUSSING": "reply, done, bites, today, pause, snooze, stop",
    "QUIZZING": "answer, bites, today, pause, snooze, stop",
    "CHECKING": "check_answer, refresh, bites, done, today, pause, snooze, stop",
    "AWAITING_REPLY": "done, bites, today, pause, snooze, stop",
    "BITE_DONE": "another, quiz, bites, refresh, check, review, wrap, today, scope, pause, snooze, stop",
}

QUIZ_EXCERPT_LIMIT = 2_000
CHECK_BITE_BUDGET = 4_000
VERDICT_LABEL = {
    "solid": "Solid understanding",
    "mostly_correct": "Mostly correct",
    "partial": "Partial understanding",
    "needs_review": "Needs review",
}


class Runner:
    def __init__(self, store: Store, llm, now=None, progress=None, rng=None, image_gen=None):
        self.store = store
        self.llm = llm
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._rng = rng
        self._image_gen = image_gen
        self._pending_map_id = None
        self.deferred_job = None
        self.last_media: list[dict] = []
        self._report = progress or (lambda _message: None)
        self.mapper = Mapper(store, llm, progress=self._report)

    def now(self) -> datetime:
        value = self._now() if callable(self._now) else self._now
        if value.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return value.astimezone(timezone.utc)

    # --- topic & source management ---

    def create_topic(self, title: str) -> str:
        clean_title = title.strip()
        if not clean_title:
            return "Topic title cannot be empty."
        with self.store.transaction():
            item_id = self._allocate_id(item_id_base(clean_title))
            self.store.insert_item(item_id, clean_title, content_hash=None)
            self.store.set_focus(item_id)
            item = self.store.item(item_id)
            return self._with_session(
                item,
                f"Created topic \"{clean_title}\". Add documents with add <path_or_url>, then run scope when ready.",
            )

    def ingest(self, path: str, data: bytes | None = None, topic_id: str | None = None) -> str:
        if topic_id is not None:
            return self.add_source(path, data=data, topic_id=topic_id)
        with self.store.transaction():
            if data is None:
                data = open(path, "rb").read()
            digest = content_hash(data)
            existing = self.store.item_by_hash(digest)
            if existing:
                return f"This document is already enrolled as {existing['item_id']}. use {existing['item_id']}"
            bundle = load_bundle(path, data)
            item_id = self._allocate_id(item_id_base(bundle.title))
            self.store.insert_item(item_id, bundle.title, content_hash=None)
            self.store.insert_source(
                item_id, "s1", bundle.title, digest, source_order=0, added_at=iso(self.now())
            )
            self.store.insert_sections(item_id, bundle.sections, source_id="s1")
            self.store.set_focus(item_id)
            item = self.store.item(item_id)
            return self._with_session(item, self._scope_question(item))

    def add_source(self, path: str, data: bytes | None = None, topic_id: str | None = None) -> str:
        with self.store.transaction():
            self._expire_all()
            if topic_id in (None, "", "current", "focused"):
                focus_id = self.store.focus()
                if not focus_id:
                    return "No session is focused.\n" + self._sessions_text()
                item = self.store.item(focus_id)
            else:
                item = self.store.item(topic_id)
                if item is None:
                    return f"No session named {topic_id}."
            if item["phase"] == "STOPPED":
                return f"{item['item_id']} is stopped. resume {item['item_id']}"
            if data is None:
                data = open(path, "rb").read()
            digest = content_hash(data)
            dup = self.store.source_by_hash(item["item_id"], digest)
            if dup:
                return self._with_session(
                    item,
                    f"This document is already in {item['item_id']} as {dup['source_id']} ({dup['title']}).",
                )
            bundle = load_bundle(path, data)
            source_id = self.store.next_source_id(item["item_id"])
            self.store.insert_source(
                item["item_id"],
                source_id,
                bundle.title,
                digest,
                added_at=iso(self.now()),
            )
            self.store.insert_sections(item["item_id"], bundle.sections, source_id=source_id)
            self.store.set_focus(item["item_id"])

            if item["phase"] in {"DISCUSSING", "QUIZZING", "CHECKING", "AWAITING_REPLY"}:
                self.store.sync_item_scope_summary(item["item_id"])
                return self._with_session(
                    item,
                    f"Added [{source_id}] {bundle.title} ({len(bundle.sections)} sections) to this topic. "
                    "Finish or park the current bite, then run scope to map it.",
                )

            # Clear stale drafts on unscoped sources so the new source is included cleanly.
            for src in self.store.sources(item["item_id"]):
                if src["scope"] is None and src["scope_draft"] is not None:
                    self.store.save_source_scope(item["item_id"], src["source_id"], None, None)
            if item["phase"] == "BITE_DONE":
                self.store.clear_pending(item["item_id"])
            item["phase"] = "SCOPING"
            self.store.save_item_flags(item)
            self.store.sync_item_scope_summary(item["item_id"])
            item = self.store.item(item["item_id"])
            return self._with_session(
                item,
                f"Added [{source_id}] {bundle.title}.\n" + self._scope_question(item),
            )

    def sources(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            srcs = self.store.sources(item["item_id"])
            if not srcs:
                return self._with_session(item, "No sources in this topic yet. Use add <path_or_url>.")
            lines = [f"Sources ({len(srcs)}):"]
            for src in srcs:
                secs = self.store.sections(item["item_id"], source_id=src["source_id"])
                if src["scope"] is None:
                    status = "unscoped"
                else:
                    chosen = len(src["scope"].get("section_ids") or [])
                    status = "excluded" if chosen == 0 else f"scoped ({chosen}/{len(secs)} sections)"
                lines.append(f"[{src['source_id']}] {src['title']} · {len(secs)} sections · {status}")
            return self._with_session(item, "\n".join(lines))

    def remove_source(self, source_id: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] in {"DISCUSSING", "QUIZZING", "CHECKING", "AWAITING_REPLY", "STOPPED"}:
                return self._refuse(item)
            src = self.store.source(item["item_id"], source_id)
            if src is None:
                return self._with_session(item, f"No source named {source_id} in this topic.")
            title = src["title"]
            self.store.delete_source(item["item_id"], source_id)
            self.store.sync_item_scope_summary(item["item_id"])
            remaining_sources = self.store.sources(item["item_id"])
            existing_nodes = self.store.nodes(item["item_id"])
            if not remaining_sources:
                self.store.replace_dag(item["item_id"], [], [])
                self.store.clear_pending(item["item_id"])
                item["phase"] = "SCOPING"
                item["diagnostic_queue"] = [] if item["diagnostic_queue"] is not None else None
                self.store.save_item_flags(item)
                return self._with_session(
                    item,
                    f"Removed [{source_id}] {title}. This topic has no sources left; add one to continue.",
                )
            if existing_nodes:
                node_objs = [
                    Node(
                        concept_key=n["concept_key"],
                        title=n["title"],
                        principle=n["principle"],
                        source_spans=list(n["source_spans"]),
                        supporting_context=list(n["supporting_context"]),
                        examples=list(n["examples"]),
                        visualizations=list(n["visualizations"]),
                        angles=list(n["angles"]),
                        material_gaps=list(n["material_gaps"]),
                    )
                    for n in existing_nodes
                ]
                edge_objs = [Edge(e["src"], e["dst"], e["relation"]) for e in self.store.edges(item["item_id"])]
                order_map = self.mapper.section_order_map(item["item_id"])
                kept_nodes, kept_edges, dropped_keys = graph.prune_source_from_dag(
                    node_objs, edge_objs, source_id, order_map
                )
                self.store.replace_dag(item["item_id"], kept_nodes, kept_edges)
                if item["diagnostic_queue"] is not None:
                    living = {n.concept_key for n in kept_nodes}
                    item["diagnostic_queue"] = [k for k in item["diagnostic_queue"] if k in living]
                if not kept_nodes and not self.mapper.scoped_sources(item["item_id"]):
                    item["phase"] = "SCOPING"
                elif item["phase"] == "BITE_DONE":
                    self.store.clear_pending(item["item_id"])
                    item["phase"] = "SYLLABUS_ACTIVE"
                self.store.save_item_flags(item)
                return self._with_session(
                    item,
                    f"Removed [{source_id}] {title}. Dropped {len(dropped_keys)} concepts "
                    f"({len(kept_nodes)} remaining). Cards stay in your memory.",
                )
            return self._with_session(
                item,
                f"Removed [{source_id}] {title}.\n" + self._scope_question(item),
            )

    def scope(self, answer: str, bite_id: str | None = None, defer_map: bool = False) -> str:
        self._pending_map_id = None
        self.deferred_job = None
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] in {"DISCUSSING", "QUIZZING", "CHECKING", "AWAITING_REPLY", "STOPPED"}:
                return self._refuse(item)
            text = self._handle_scope(item, answer)
            map_id = self._pending_map_id
            self._pending_map_id = None
        if map_id and defer_map:
            item = self.store.item(map_id)
            total = len(self.mapper.map_parts(map_id))
            self.deferred_job = {"kind": "map", "item_id": map_id, "total": total}
            return self._with_session(
                item,
                f"Mapping {total} {'part' if total == 1 else 'parts'} in the background, "
                f"{self.mapper.estimate(total)}. I'll send the concept map when it's done.",
            )
        if map_id:
            return self._map(self.store.item(map_id))
        return text

    def map_item(self, item_id: str) -> str:
        item = self.store.item(item_id)
        if item is None:
            return f"No session named {item_id}."
        if item["phase"] not in {"SCOPING", "SYLLABUS_ACTIVE", "BITE_DONE"} or not self.mapper.scoped_sources(item_id):
            return self._with_session(item, "Nothing is waiting to be mapped.")
        return self._map(item)

    def sessions(self) -> str:
        with self.store.transaction():
            self._expire_all()
            return self._sessions_text()

    def use(self, item_id: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            self._expire_all()
            item = self.store.item(item_id)
            if item is None:
                return f"No session named {item_id}."
            if bite_id is not None and not self._bite_current(item, bite_id):
                return "That bite has moved on."
            if item["phase"] == "STOPPED":
                return f"{item_id} is stopped. resume {item_id}"
            if item["hidden_until"] is not None:
                item["hidden_until"] = None
                self.store.save_item_flags(item)
            self.store.set_focus(item_id)
            item = self.store.item(item_id)
            return self._with_session(item, self._current_body(item))

    def today(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            phase = item["phase"]
            if phase == "SCOPING":
                return self._with_session(item, self._scope_question(item))
            if phase in {"DISCUSSING", "QUIZZING", "CHECKING", "BITE_DONE"}:
                return self._with_session(item, self.store.pending(item["item_id"])["last_outbound"])
            if phase == "AWAITING_REPLY":
                return self._with_session(
                    item,
                    "Verification moved to spaced-repetition quizzes. Use done to save this bite for tomorrow's quiz.",
                )
            if phase == "SYLLABUS_ACTIVE":
                if self._closed(item):
                    return self._with_session(item, "Wrapped for today. another opens the next idea anyway.")
                return self._open_today(item)
            return self._refuse(item)

    def reply(self, text: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            phase = item["phase"]
            if phase == "SCOPING":
                return self._handle_scope(item, text)
            if phase == "DISCUSSING":
                return self._coach(item, text)
            if phase == "QUIZZING":
                return self._grade_quiz_answer(item, text)
            if phase == "CHECKING":
                return self._submit_check_answer(item, text)
            return self._refuse(item)

    def done(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] == "CHECKING":
                self.store.clear_pending(item["item_id"])
                item["phase"] = "SYLLABUS_ACTIVE"
                self.store.save_item_flags(item)
                return self._with_session(item, "Closed the understanding check.")
            if item["phase"] not in {"DISCUSSING", "AWAITING_REPLY"}:
                return self._refuse(item)
            return self._complete_bite(item)

    def quiz(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] not in {"SYLLABUS_ACTIVE", "BITE_DONE"}:
                return self._refuse(item)
            strategy = self._strategy(item)
            if not strategy.due_reviews:
                return self._with_session(item, self._no_quiz_due_message(item))
            item["day_closed_until"] = None
            self.store.save_item_flags(item)
            self.store.clear_pending(item["item_id"])
            return self._open_quiz(item, strategy.due_reviews)

    def answer(self, text: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] != "QUIZZING":
                return self._refuse(item)
            return self._grade_quiz_answer(item, text)

    def test(self, bite_id: str | None = None) -> str:
        """Backward-compatible command: starts a due-review quiz, or explains delayed verification."""
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            phase = item["phase"]
            if phase in {"SYLLABUS_ACTIVE", "BITE_DONE"}:
                strategy = self._strategy(item)
                if not strategy.due_reviews:
                    return self._with_session(item, self._no_quiz_due_message(item))
                item["day_closed_until"] = None
                self.store.save_item_flags(item)
                self.store.clear_pending(item["item_id"])
                return self._open_quiz(item, strategy.due_reviews)
            if phase == "QUIZZING":
                return self._with_session(item, self.store.pending(item["item_id"])["last_outbound"])
            if phase == "DISCUSSING":
                return self._with_session(
                    item,
                    "Quizzes happen on later days for spaced repetition. Use done to finish this bite, and I'll quiz you on it tomorrow.",
                )
            return self._refuse(item)

    def another(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] not in {"SYLLABUS_ACTIVE", "BITE_DONE"}:
                return self._refuse(item)
            item["day_closed_until"] = None
            self.store.save_item_flags(item)
            self.store.clear_pending(item["item_id"])
            return self._open_today(item)

    def review(self, concept_key: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] not in {"SYLLABUS_ACTIVE", "BITE_DONE"}:
                return self._refuse(item)
            node = self._node(item["item_id"], concept_key)
            card = self.store.card(concept_key)
            if node is None or card is None or not card["card_json"]:
                return self._with_session(item, f"{concept_key} is not an already-met idea in this session.")
            self.store.clear_pending(item["item_id"])
            return self._open_bite(item, node, "review")

    def bites(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] == "STOPPED":
                return self._refuse(item)
            return self._with_session(item, self._bites_text(item))

    def refresh(self, sub_id: str = "", bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            refusal = self._can_enter_bite_recall(item, action="refreshing an earlier bite")
            if refusal is not None:
                return refusal
            ref = (sub_id or "").strip()
            if not ref:
                return self._with_session(
                    item, f"Specify a sub-id to refresh (e.g. b1).\n{self._bites_text(item)}"
                )
            bite = self.store.resolve_delivered_bite(item["item_id"], ref)
            if bite is None:
                return self._with_session(
                    item, f"No learning bite {ref!r} in this topic.\n{self._bites_text(item)}"
                )
            return self._open_refresh(item, bite)

    def check_understanding(
        self, sub_id: str = "", text: str | None = None, bite_id: str | None = None
    ) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            refusal = self._can_enter_bite_recall(item, action="checking understanding of an earlier bite")
            if refusal is not None:
                return refusal
            ref = (sub_id or "").strip()
            if not ref:
                return self._with_session(
                    item, f"Specify a sub-id to check (e.g. b1).\n{self._bites_text(item)}"
                )
            bite = self.store.resolve_delivered_bite(item["item_id"], ref)
            if bite is None:
                return self._with_session(
                    item, f"No learning bite {ref!r} in this topic.\n{self._bites_text(item)}"
                )
            item["day_closed_until"] = None
            self.store.save_item_flags(item)
            inline = (text or "").strip()
            if inline:
                return self._evaluate_understanding_for_bite(item, bite, inline)
            prompt_text = (
                f"Understanding check · [{bite['sub_id']}] {bite['title']}\n\n"
                "Explain this concept in your own words — you can type or send a Telegram voice message. "
                "I'll check your conceptual accuracy, terminology, and flag any important omissions."
            )
            self.store.save_pending(
                {
                    "item_id": item["item_id"],
                    "bite_id": secrets.token_hex(4),
                    "concept_key": bite["concept_key"],
                    "kind": "check",
                    "pending_phase": "checking",
                    "transcript": [],
                    "probe": {"sub_id": bite["sub_id"], "title": bite["title"]},
                    "answer": None,
                    "last_outbound": prompt_text,
                    "quiz": None,
                    "done_at": None,
                }
            )
            item["phase"] = "CHECKING"
            self.store.save_item_flags(item)
            return self._with_session(item, prompt_text)

    def check_answer(self, text: str, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] != "CHECKING":
                return self._refuse(item)
            return self._submit_check_answer(item, text)

    def wrap(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] not in {"SYLLABUS_ACTIVE", "BITE_DONE"}:
                return self._refuse(item)
            item["phase"] = "SYLLABUS_ACTIVE"
            item["day_closed_until"] = self._day_end()
            self.store.save_item_flags(item)
            self.store.clear_pending(item["item_id"])
            return self._with_session(item, "Closed for today.")

    def pause(self, bite_id: str | None = None) -> str:
        return self._park(bite_id, snooze=False)

    def snooze(self, bite_id: str | None = None) -> str:
        return self._park(bite_id, snooze=True)

    def stop(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] == "STOPPED":
                return self._refuse(item)
            self.store.clear_pending(item["item_id"])
            item["phase"] = "STOPPED"
            item["hidden_until"] = None
            item["day_closed_until"] = None
            self.store.save_item_flags(item)
            self.store.set_focus(None)
            return self._with_session(item, "Stopped. What you already learned stays. resume brings it back.", parked=True)

    def resume(self, item_id: str) -> str:
        with self.store.transaction():
            self._expire_all()
            item = self.store.item(item_id)
            if item is None:
                return f"No session named {item_id}."
            if item["phase"] != "STOPPED":
                return f"{item_id} is not stopped."
            has_mapped = bool(self.store.nodes(item_id)) or (
                bool(self.mapper.scoped_sources(item_id)) and item["scope"] is not None
            )
            item["phase"] = "SYLLABUS_ACTIVE" if has_mapped else "SCOPING"
            self.store.save_item_flags(item)
            self.store.set_focus(item_id)
            return self._with_session(item, "Back on the route.")

    def morning(self) -> str:
        with self.store.transaction():
            self._expire_all()
            focus_id = self.store.focus()
            if focus_id is None:
                body = self._reminder(focused=None)
                return body
            item = self.store.item(focus_id)
            turn = self._morning_turn(item)
            others = self._reminder(focused=focus_id)
            if others:
                return f"{turn}\n\n{others}"
            return turn

    def state_snapshot(self) -> dict:
        """What the host agent may know about this store. Never the correct quiz answers or explanations."""
        focus_id = self.store.focus()
        focus = None
        allowed = ["ingest", "topic_new", "sessions", "use", "resume"]
        if focus_id:
            item = self.store.item(focus_id)
            pending = self.store.pending(focus_id)
            phase = item["phase"]
            concept = None
            quiz_view = None
            check_view = None
            if phase == "QUIZZING" and pending is not None and pending.get("quiz"):
                quiz = pending["quiz"]
                questions = quiz.get("questions") or []
                idx = quiz.get("current_index", 0)
                if 0 <= idx < len(questions):
                    q = questions[idx]
                    concept = {
                        "concept_key": q["concept_key"],
                        "title": q["concept_title"],
                    }
                    quiz_view = {
                        "current": idx + 1,
                        "total": len(questions),
                        "question_type": q["question_type"],
                        "concept_key": q["concept_key"],
                        "concept_title": q["concept_title"],
                        "prompt": q["prompt"],
                        "choices": list(q["choices"]) if q.get("choices") else None,
                    }
            elif phase == "CHECKING" and pending is not None:
                probe_meta = pending.get("probe") if isinstance(pending.get("probe"), dict) else {}
                sub_id = probe_meta.get("sub_id")
                bite = (
                    self.store.delivered_bite(focus_id, sub_id)
                    if sub_id
                    else self.store.delivered_bite_by_concept(focus_id, pending["concept_key"])
                )
                node = self._node(focus_id, pending["concept_key"])
                title = (node["title"] if node else None) or (bite["title"] if bite else pending["concept_key"])
                principle = (node["principle"] if node else None) or (bite["summary"] if bite else "")
                key_terms = extract_key_terms(
                    node or {"concept_key": pending["concept_key"], "title": title, "principle": principle},
                    bite["messages"] if bite else None,
                )
                concept = {
                    "concept_key": pending["concept_key"],
                    "sub_id": bite["sub_id"] if bite else sub_id,
                    "title": title,
                    "principle": principle,
                    "key_terms": key_terms,
                }
                check_view = {
                    "sub_id": bite["sub_id"] if bite else sub_id,
                    "concept_key": pending["concept_key"],
                    "title": title,
                    "principle": principle,
                    "key_terms": key_terms,
                    "supporting_context": list(node["supporting_context"][:5]) if node else [],
                }
            elif pending is not None:
                node = self._node(focus_id, pending["concept_key"])
                bite = self.store.delivered_bite_by_concept(focus_id, pending["concept_key"])
                if node is not None or bite is not None:
                    title = node["title"] if node else bite["title"]
                    principle = node["principle"] if node else bite["summary"]
                    concept = {
                        "concept_key": pending["concept_key"],
                        "title": title,
                        "principle": principle,
                    }
                    if bite is not None:
                        concept["sub_id"] = bite["sub_id"]
                    if phase == "DISCUSSING":
                        concept["key_terms"] = extract_key_terms(
                            node or {"concept_key": pending["concept_key"], "title": title, "principle": principle},
                            bite["messages"] if bite else None,
                        )
            sources_view = [
                {
                    "source_id": src["source_id"],
                    "title": src["title"],
                    "sections": len(self.store.sections(focus_id, source_id=src["source_id"])),
                    "scoped": src["scope"] is not None,
                }
                for src in self.store.sources(focus_id)
            ]
            focus = {
                "item_id": focus_id,
                "title": item["title"],
                "phase": phase,
                "label": self._light_label(item),
                "bite_id": pending["bite_id"] if pending else None,
                "kind": pending["kind"] if pending else None,
                "concept": concept,
                "turns": sum(1 for turn in pending["transcript"] if turn["role"] == "learner") if pending else 0,
                "last_sent": (pending["last_outbound"] or "")[:1_500] if pending else None,
                "probe": None,
                "quiz": quiz_view,
                "check": check_view,
                "bites_count": len(self.store.delivered_bites(focus_id)),
                "scope_question": self._scope_question(item)[:1_500] if phase == "SCOPING" else None,
                "sources": sources_view,
            }
            allowed = [event.strip() for event in APPLIES.get(phase, "").split(",") if event.strip()]
            if phase == "DISCUSSING" and pending is not None and pending["kind"] in {"refresh", "review"}:
                for extra in ("refresh", "check"):
                    if extra not in allowed:
                        allowed.append(extra)
            if phase == "STOPPED":
                allowed = ["resume", "sessions", "use"]
        others = [
            {
                "item_id": item["item_id"],
                "title": item["title"],
                "label": self._light_label(item),
                "due": self._due_count(item) if item["phase"] != "STOPPED" else 0,
                "source_count": len(self.store.sources(item["item_id"])),
            }
            for item in self.store.items()
            if item["item_id"] != focus_id
        ]
        return {"focus": focus, "allowed": allowed, "others": others}

    def _light_label(self, item) -> str:
        if item["phase"] == "STOPPED":
            return "stopped"
        if item["hidden_until"] is not None:
            return "snoozed"
        if item["day_closed_until"] is not None:
            return "wrapped"
        return PHASE_LABEL[item["phase"]]

    def free_text_event(self) -> str | None:
        """With no focus, free text is not a Prometeo event."""
        focus_id = self.store.focus()
        if not focus_id:
            return None
        item = self.store.item(focus_id)
        if item["phase"] == "SCOPING":
            return "scope"
        if item["phase"] == "DISCUSSING":
            return "reply"
        if item["phase"] == "QUIZZING":
            return "answer"
        if item["phase"] == "CHECKING":
            return "check_answer"
        return None

    # --- scope and mapping ---

    def _scope_targets(self, item_id: str) -> list[dict]:
        """Sources currently awaiting scoping (unscoped first; else all sources for re-scoping)."""
        all_sources = self.store.sources(item_id)
        unscoped = [s for s in all_sources if s["scope"] is None]
        return unscoped if unscoped else all_sources

    def _handle_scope(self, item, answer: str) -> str:
        item_id = item["item_id"]
        all_sources = self.store.sources(item_id)
        if not all_sources:
            return self._with_session(
                item, "This topic has no sources yet. Add a document with add <path_or_url>."
            )
        targets = self._scope_targets(item_id)
        targets_with_sections = [
            (src, self.store.sections(item_id, source_id=src["source_id"])) for src in targets
        ]
        lowered = answer.strip().lower()
        if lowered in {"subset", "a subset"}:
            if len(targets) > 1:
                return self._with_session(
                    item,
                    "Which part? Source/section ids (like s1:3 s2:whole), names, or a short description.",
                )
            return self._with_session(item, "Which part? Section numbers, names, or a short description.")
        if lowered == "change":
            for src in targets:
                self.store.save_source_scope(item_id, src["source_id"], src["scope"], None)
            self.store.sync_item_scope_summary(item_id)
            return self._with_session(item, self._scope_question(item))
        if scope_mod.is_whole(answer):
            selections = {
                src["source_id"]: {"mode": "whole", "section_ids": [s["section_id"] for s in secs], "query": ""}
                for src, secs in targets_with_sections
            }
            self._arm_map_sources(item, selections)
            return ""
        if self._confirms_draft(item, answer, targets_with_sections):
            drafted = {src["source_id"]: src["scope_draft"] for src in all_sources if src["scope_draft"] is not None}
            if drafted:
                selections: dict[str, dict] = {}
                for src in targets:
                    sid = src["source_id"]
                    if sid in drafted:
                        selections[sid] = drafted[sid]
                    elif src["scope"] is None:
                        selections[sid] = {"mode": "excluded", "section_ids": [], "query": ""}
                self._arm_map_sources(item, selections)
                return ""
            if item["phase"] == "SCOPING" and self.mapper.scoped_sources(item_id):
                self._pending_map_id = item_id
                return ""
            return self._with_session(item, "Nothing is waiting to confirm.\n" + self._scope_question(item))

        kind, grouped = scope_mod.classify_multi(answer, targets_with_sections)
        if kind == "empty":
            return self._with_session(item, self._scope_question(item))
        if kind == "description":
            grouped = self._resolve_scope_description(item, answer, targets_with_sections)
            if isinstance(grouped, str):
                return grouped
            if not grouped:
                return self._with_session(item, "That didn't match any section. Still scoping.")
        elif kind == "numbers" and not grouped:
            return self._with_session(item, "None of those section numbers are in the outline.")
        if not grouped:
            return self._with_session(item, self._scope_question(item))

        mode = "whole" if kind == "whole" else "focus"
        query = "" if mode == "whole" else answer.strip()
        for src in targets:
            sid = src["source_id"]
            if sid in grouped:
                draft = {"mode": mode, "section_ids": grouped[sid], "query": query}
            else:
                draft = None
            self.store.save_source_scope(item_id, sid, src["scope"], draft)
        self.store.sync_item_scope_summary(item_id)
        return self._with_session(item, self._draft_message(item_id, grouped))

    def _resolve_scope_description(
        self,
        item: dict,
        answer: str,
        targets_with_sections: list[tuple[dict, list[dict]]],
    ) -> dict[str, list[str]] | str:
        if len(targets_with_sections) == 1:
            src, sections = targets_with_sections[0]
            outline = [{"section_id": s["section_id"], "label": s["label"]} for s in sections]
            try:
                resolved = call_skill(
                    self.llm,
                    "scope",
                    {"outline": outline, "answer": answer},
                    validate_scope,
                    0.0,
                )
            except SkillFailure:
                return self._with_session(item, "I couldn't resolve that focus. Try section numbers or names.")
            known = {s["section_id"] for s in sections}
            raw_ids = resolved.get("section_ids") or (
                resolved["selections"][0]["section_ids"] if resolved.get("selections") else []
            )
            chosen = [sid for sid in raw_ids if sid in known]
            ids = scope_mod.expand([s["section_id"] for s in sections], chosen)
            return {src["source_id"]: ids} if ids else {}

        outline = [
            {
                "source_id": src["source_id"],
                "source_title": src["title"],
                "section_id": s["section_id"],
                "label": s["label"],
            }
            for src, secs in targets_with_sections
            for s in secs
        ]
        try:
            resolved = call_skill(
                self.llm,
                "scope",
                {"outline": outline, "answer": answer},
                validate_scope,
                0.0,
            )
        except SkillFailure:
            return self._with_session(item, "I couldn't resolve that focus. Try source/section ids or names.")
        by_src = {src["source_id"]: secs for src, secs in targets_with_sections}
        grouped: dict[str, list[str]] = {}
        if "selections" in resolved:
            for entry in resolved["selections"]:
                sid = entry["source_id"]
                if sid not in by_src:
                    continue
                secs = by_src[sid]
                known = {s["section_id"] for s in secs}
                chosen = [sec_id for sec_id in entry["section_ids"] if sec_id in known]
                expanded = scope_mod.expand([s["section_id"] for s in secs], chosen)
                if expanded:
                    grouped[sid] = expanded
        elif "section_ids" in resolved:
            for token in resolved["section_ids"]:
                if ":" in token:
                    sid, sec_id = token.split(":", 1)
                    if sid in by_src:
                        secs = by_src[sid]
                        known = {s["section_id"] for s in secs}
                        if sec_id in known:
                            grouped.setdefault(sid, []).append(sec_id)
            for sid, chosen in list(grouped.items()):
                secs = by_src[sid]
                grouped[sid] = scope_mod.expand([s["section_id"] for s in secs], chosen)
        return grouped

    def _arm_map_sources(self, item: dict, selections: dict[str, dict]) -> None:
        item_id = item["item_id"]
        for source_id, scope_obj in selections.items():
            self.store.save_source_scope(item_id, source_id, scope_obj, None)
        self.store.sync_item_scope_summary(item_id)
        self._pending_map_id = item_id

    def _confirms_draft(
        self,
        item: dict,
        answer: str,
        targets_with_sections: list[tuple[dict, list[dict]]],
    ) -> bool:
        if scope_mod.is_yes(answer):
            return True
        drafts = [src["scope_draft"] for src, _ in targets_with_sections if src["scope_draft"] is not None]
        if not drafts:
            return False
        kind, _grouped = scope_mod.classify_multi(answer, targets_with_sections)
        if kind == "empty":
            return True
        return kind == "whole" and all(d.get("mode") == "whole" for d in drafts)

    def _map(self, item) -> str:
        return self.mapper.map_item(
            item,
            strategy_fn=self._strategy,
            now_fn=self.now,
            with_session_fn=self._with_session,
            mapping_message_fn=self._mapping_message,
        )

    # --- Part 1: Learning bites ---

    def _open_today(self, item) -> str:
        strategy = self._strategy(item)
        if strategy.today is None:
            return self._with_session(item, self._idle_message(item, strategy))
        if strategy.today.kind == "quiz":
            return self._open_quiz(item, strategy.due_reviews)
        node = self._node(item["item_id"], strategy.today.concept_key)
        return self._open_bite(item, node, strategy.today.kind)

    def _open_bite(self, item, node: dict, kind: str) -> str:
        self.last_media = []
        payload = self._bite_payload(item, node, kind, "open", [])
        try:
            result = call_skill(self.llm, "bite", payload, validate_open_coach, 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't open the bite: {exc}")
        self._maybe_generate_image(result.get("image"))
        self.store.record_delivered_bite(
            item_id=item["item_id"],
            concept_key=node["concept_key"],
            title=node["title"],
            summary=node["principle"],
            messages=list(result["messages"]),
            media=list(self.last_media),
            delivered_at=iso(self.now()),
        )
        messages = result["messages"] + [FORK_LINE]
        body = "\n\n".join(messages)
        transcript = [{"role": "bite", "text": message} for message in messages]
        self.store.save_pending(
            {
                "item_id": item["item_id"],
                "bite_id": secrets.token_hex(4),
                "concept_key": node["concept_key"],
                "kind": kind,
                "pending_phase": "discussing",
                "transcript": transcript,
                "probe": None,
                "answer": None,
                "last_outbound": body,
                "quiz": None,
                "done_at": None,
            }
        )
        item["phase"] = "DISCUSSING"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _coach(self, item, text: str) -> str:
        self.last_media = []
        pending = self.store.pending(item["item_id"])
        pending["transcript"].append({"role": "learner", "text": text})
        self.store.save_pending(pending)
        node = self._node_or_bite_fallback(item["item_id"], pending["concept_key"])
        bite_kind = "review" if pending["kind"] == "refresh" else pending["kind"]
        payload = self._bite_payload(item, node, bite_kind, "coach", pending["transcript"])
        try:
            result = call_skill(self.llm, "bite", payload, validate_open_coach, 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't continue the conversation: {exc}")
        messages = result["messages"] + [FORK_LINE]
        pending["transcript"].extend({"role": "bite", "text": message} for message in messages)
        pending["last_outbound"] = "\n\n".join(messages)
        self.store.save_pending(pending)
        self._maybe_generate_image(result.get("image"))
        return self._with_session(item, pending["last_outbound"])

    def _maybe_generate_image(self, image_spec: dict | None) -> None:
        if not isinstance(image_spec, dict) or not image_spec.get("needed"):
            return
        if self._image_gen is None:
            return
        prompt = str(image_spec.get("prompt") or "").strip()
        if not prompt:
            return
        caption = str(image_spec.get("caption") or "").strip()
        try:
            media = self._image_gen(prompt, caption)
        except Exception:  # noqa: BLE001 — never fail a textual learning bite because of an image error
            return
        if isinstance(media, dict) and media.get("path"):
            self.last_media.append(
                {
                    "path": str(media["path"]),
                    "mime_type": str(media.get("mime_type") or "image/png"),
                    "caption": str(media.get("caption") or caption),
                }
            )

    def _complete_bite(self, item) -> str:
        pending = self.store.pending(item["item_id"])
        concept_key = pending["concept_key"]
        kind = pending["kind"]
        node = self._node(item["item_id"], concept_key)
        bite = self.store.delivered_bite_by_concept(item["item_id"], concept_key)
        title = (node["title"] if node else None) or (bite["title"] if bite else concept_key)
        card_row = self.store.card(concept_key)
        now = self.now()
        next_day = self._day_end()
        if kind == "refresh" and card_row is not None and card_row["card_json"]:
            note = f"Done refreshing \"{title}\"."
        elif card_row is None or not card_row["card_json"]:
            if card_row is None:
                self.store.ensure_card_row(
                    concept_key, title, (node["principle"] if node else (bite["summary"] if bite else "")), item["item_id"]
                )
                card_row = self.store.card(concept_key)
            card = Card(due=next_day)
            card_row["card_json"] = card.to_json()
            card_row["mastery_probability"] = 0.0
            card_row["last_rating"] = "studied"
            self.store.save_card(card_row)
            note = f"Saved \"{title}\" — I'll quiz you on it starting tomorrow."
        else:
            card = Card.from_json(card_row["card_json"])
            card.due = next_day
            card_row["card_json"] = card.to_json()
            self.store.save_card(card_row)
            note = f"Refreshed \"{title}\" — I'll quiz you on it tomorrow."

        # Part 2: right after a learning bite, run the spaced-repetition quiz on due topics from earlier days.
        if kind in {"new", "diagnostic"}:
            strategy = self._strategy(item)
            if strategy.due_reviews:
                quiz_turn = self._open_quiz(item, strategy.due_reviews, prefix=note)
                if item["phase"] == "QUIZZING":
                    return quiz_turn
                body = f"{note}\nCouldn't start the review quiz right now — use quiz to try again.\n{END_QUESTION}"
                pending["pending_phase"] = "bite_done"
                pending["probe"] = None
                pending["answer"] = None
                pending["quiz"] = None
                pending["done_at"] = now
                pending["last_outbound"] = body
                self.store.save_pending(pending)
                item["phase"] = "BITE_DONE"
                self.store.save_item_flags(item)
                return self._with_session(item, body)

        body = f"{note}\n{END_QUESTION}"
        pending["pending_phase"] = "bite_done"
        pending["probe"] = None
        pending["answer"] = None
        pending["quiz"] = None
        pending["done_at"] = now
        pending["last_outbound"] = body
        self.store.save_pending(pending)
        item["phase"] = "BITE_DONE"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _collect_excerpts(self, item_id: str, node: dict, char_budget: int) -> tuple[dict, list[dict]]:
        """Collect primary source_excerpt and (when spanning >1 source) multi-source excerpts."""
        sections_by_key = {
            (s["source_id"], s["section_id"]): s for s in self.store.sections(item_id)
        }
        multi_source = len(self.store.sources(item_id)) > 1
        seen_sources: list[dict] = []
        seen_ids: set[str] = set()
        for span in node["source_spans"]:
            sid = span.get("source_id", "s1")
            if sid in seen_ids:
                continue
            section = sections_by_key.get((sid, span["section_id"]))
            if section is None:
                continue
            seen_ids.add(sid)
            chunks = chunk_text(section["text"])
            chunk_idx = span["chunk"] if 0 <= span["chunk"] < len(chunks) else 0
            entry = {
                "section_id": span["section_id"],
                "label": span["label"],
                "text": chunks[chunk_idx],
            }
            if multi_source:
                entry["source_id"] = sid
                entry["source_title"] = span.get("source_title") or section.get("source_title", "")
            seen_sources.append(entry)
            if len(seen_sources) >= 3:
                break

        if not seen_sources:
            empty = {"section_id": "", "label": "", "text": ""}
            return empty, []

        if len(seen_sources) == 1:
            primary = dict(seen_sources[0])
            primary["text"] = primary["text"][:char_budget]
            return primary, []

        per_source = max(400, char_budget // len(seen_sources))
        clipped = [{**entry, "text": entry["text"][:per_source]} for entry in seen_sources]
        return clipped[0], clipped

    def _bite_payload(self, item, node, kind, turn, transcript) -> dict:
        primary_excerpt, multi_excerpts = self._collect_excerpts(item["item_id"], node, CHUNK_LIMIT)
        preds = []
        for edge in self.store.edges(item["item_id"]):
            if edge["dst"] == node["concept_key"]:
                card = self.store.card(edge["src"])
                principle = card["principle"] if card else ""
                preds.append({"concept_key": edge["src"], "principle": principle})
        card = self.store.card(node["concept_key"])
        last_review = None
        if kind == "review" and card and card["card_json"]:
            rows = self.store.reviews_for(node["concept_key"])
            if rows:
                delta = rows[-1]["delta"]
                last_review = {
                    "rating": delta["rating"],
                    "failure_reason": delta["failure_reason"],
                    "observed": delta["observed"],
                }
        payload = {
            "turn": turn,
            "kind": kind,
            "concept": {
                "concept_key": node["concept_key"],
                "title": node["title"],
                "principle": node["principle"],
                "supporting_context": node["supporting_context"],
                "examples": node["examples"],
                "visualizations": node["visualizations"],
                "angles": node["angles"],
                "material_gaps": node["material_gaps"],
            },
            "source_excerpt": primary_excerpt,
            "prerequisites": preds,
            "last_probe_type": card["last_probe_type"] if card else None,
            "last_review": last_review,
            "artifacts": [],
            "transcript": transcript,
        }
        if multi_excerpts:
            payload["source_excerpts"] = multi_excerpts
        return payload

    # --- Bite history, refresh, and formative understanding check ---

    def _can_enter_bite_recall(self, item, *, action: str) -> str | None:
        phase = item["phase"]
        if phase in {"SYLLABUS_ACTIVE", "BITE_DONE", "CHECKING"}:
            return None
        if phase == "DISCUSSING":
            pending = self.store.pending(item["item_id"])
            if pending is not None and pending["kind"] in {"refresh", "review"}:
                return None
            return self._with_session(
                item, f"Finish this bite with done (or pause it) before {action}."
            )
        return self._refuse(item)

    def _bites_text(self, item) -> str:
        rows = self.store.delivered_bites(item["item_id"])
        if not rows:
            return "No learning bites have been delivered for this topic yet. Start with today."
        lines = [f"Learning bites ({len(rows)}):"]
        for row in rows:
            desc = brief_description(row["summary"], limit=160)
            if desc:
                lines.append(f"[{row['sub_id']}] {row['title']} — {desc}")
            else:
                lines.append(f"[{row['sub_id']}] {row['title']}")
        return "\n".join(lines)

    def _node_or_bite_fallback(self, item_id: str, concept_key: str, bite: dict | None = None) -> dict:
        node = self._node(item_id, concept_key)
        if node is not None:
            return node
        row = bite or self.store.delivered_bite_by_concept(item_id, concept_key)
        return {
            "concept_key": concept_key,
            "title": row["title"] if row else concept_key,
            "principle": row["summary"] if row else "",
            "source_spans": [],
            "supporting_context": [],
            "examples": [],
            "visualizations": [],
            "angles": [],
            "material_gaps": [],
        }

    def _open_refresh(self, item, bite: dict) -> str:
        self.last_media = []
        stored_messages = [m for m in bite["messages"] if str(m).strip()]
        if stored_messages:
            self.last_media = [
                {
                    "path": str(m["path"]),
                    "mime_type": str(m.get("mime_type") or "image/png"),
                    "caption": str(m.get("caption") or ""),
                }
                for m in bite["media"]
                if isinstance(m, dict) and m.get("path") and Path(str(m["path"])).is_file()
            ]
            first = f"[{bite['sub_id']}] {bite['title']}\n\n{stored_messages[0]}"
            messages = [first, *stored_messages[1:], FORK_LINE]
        else:
            node = self._node_or_bite_fallback(item["item_id"], bite["concept_key"], bite)
            payload = self._bite_payload(item, node, "review", "open", [])
            try:
                result = call_skill(self.llm, "bite", payload, validate_open_coach, 0.0)
            except SkillFailure as exc:
                return self._with_session(item, f"Couldn't refresh the bite: {exc}")
            self._maybe_generate_image(result.get("image"))
            self.store.update_delivered_bite_content(
                item["item_id"], bite["sub_id"], list(result["messages"]), list(self.last_media)
            )
            first = f"[{bite['sub_id']}] {bite['title']}\n\n{result['messages'][0]}"
            messages = [first, *result["messages"][1:], FORK_LINE]

        body = "\n\n".join(messages)
        transcript = [{"role": "bite", "text": m} for m in messages]
        item["day_closed_until"] = None
        self.store.clear_pending(item["item_id"])
        self.store.save_pending(
            {
                "item_id": item["item_id"],
                "bite_id": secrets.token_hex(4),
                "concept_key": bite["concept_key"],
                "kind": "refresh",
                "pending_phase": "discussing",
                "transcript": transcript,
                "probe": {"sub_id": bite["sub_id"]},
                "answer": None,
                "last_outbound": body,
                "quiz": None,
                "done_at": None,
            }
        )
        item["phase"] = "DISCUSSING"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _submit_check_answer(self, item, text: str) -> str:
        submission = str(text or "").strip()
        if not submission:
            return self._with_session(
                item, "Please send your explanation (text or voice message) so I can check your understanding."
            )
        pending = self.store.pending(item["item_id"])
        probe_meta = pending.get("probe") if pending and isinstance(pending.get("probe"), dict) else {}
        sub_id = probe_meta.get("sub_id")
        bite = (
            self.store.delivered_bite(item["item_id"], sub_id)
            if sub_id
            else self.store.delivered_bite_by_concept(item["item_id"], pending["concept_key"])
        )
        if bite is None:
            bite = {
                "sub_id": sub_id or "b1",
                "concept_key": pending["concept_key"],
                "title": probe_meta.get("title") or pending["concept_key"],
                "summary": "",
                "messages": [],
                "media": [],
            }
        return self._evaluate_understanding_for_bite(item, bite, submission)

    def _evaluate_understanding_for_bite(self, item, bite: dict, submission: str) -> str:
        self.last_media = []
        node = self._node_or_bite_fallback(item["item_id"], bite["concept_key"], bite)
        primary_excerpt, multi_excerpts = self._collect_excerpts(item["item_id"], node, CHUNK_LIMIT)
        preds = []
        for edge in self.store.edges(item["item_id"]):
            if edge["dst"] == node["concept_key"]:
                card = self.store.card(edge["src"])
                preds.append({"concept_key": edge["src"], "principle": card["principle"] if card else ""})
        delivered_clipped: list[str] = []
        budget = CHECK_BITE_BUDGET
        for msg in bite.get("messages") or []:
            if budget <= 0:
                break
            chunk = str(msg)[:budget]
            delivered_clipped.append(chunk)
            budget -= len(chunk)
        payload = {
            "topic_title": item["title"],
            "sub_id": bite["sub_id"],
            "concept": {
                "concept_key": node["concept_key"],
                "title": node["title"],
                "principle": node["principle"],
                "supporting_context": node["supporting_context"],
                "examples": node["examples"],
                "angles": node["angles"],
                "material_gaps": node["material_gaps"],
            },
            "delivered_bite": delivered_clipped,
            "source_excerpt": primary_excerpt,
            "prerequisites": preds,
            "learner_explanation": submission,
        }
        if multi_excerpts:
            payload["source_excerpts"] = multi_excerpts
        try:
            evaluation = call_skill(
                self.llm, "check_understanding", payload, validate_check_understanding, 0.0
            )
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't check your understanding right now: {exc}")

        now = self.now()
        self.store.insert_understanding_check(
            {
                "item_id": item["item_id"],
                "sub_id": bite["sub_id"],
                "concept_key": bite["concept_key"],
                "submission": submission,
                "evaluation": evaluation,
                "created_at": now,
            }
        )
        body = self._format_understanding_feedback(bite, evaluation)
        self.store.save_pending(
            {
                "item_id": item["item_id"],
                "bite_id": secrets.token_hex(4),
                "concept_key": bite["concept_key"],
                "kind": "check",
                "pending_phase": "bite_done",
                "transcript": [],
                "probe": {"checked_sub_id": bite["sub_id"], "title": bite["title"]},
                "answer": submission,
                "last_outbound": body,
                "quiz": None,
                "done_at": now,
            }
        )
        item["phase"] = "BITE_DONE"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _format_understanding_feedback(self, bite: dict, evaluation: dict) -> str:
        verdict = VERDICT_LABEL.get(evaluation["verdict"], evaluation["verdict"])
        sections = [f"Understanding check · [{bite['sub_id']}] {bite['title']} — {verdict}"]
        if evaluation["what_is_right"]:
            lines = ["What you got right:"] + [f"• {item}" for item in evaluation["what_is_right"]]
            sections.append("\n".join(lines))
        if evaluation["concept_feedback"]:
            lines = ["Concept feedback:"] + [f"• {item}" for item in evaluation["concept_feedback"]]
            sections.append("\n".join(lines))
        if evaluation["terminology_feedback"]:
            lines = ["Terminology:"] + [f"• {item}" for item in evaluation["terminology_feedback"]]
            sections.append("\n".join(lines))
        if evaluation["important_omissions"]:
            lines = ["Important omissions:"] + [f"• {item}" for item in evaluation["important_omissions"]]
            sections.append("\n".join(lines))
        sections.append(evaluation["summary"])
        sections.append(END_QUESTION)
        return "\n\n".join(sections)

    # --- Part 2: Spaced-repetition quiz (MCQ & True/False) ---

    def _open_quiz(self, item, due_keys: list[str], prefix: str | None = None) -> str:
        settings = self.store.settings()
        last_types = {
            key: (self.store.card(key) or {}).get("last_probe_type")
            for key in due_keys
        }
        slots = quiz_map.plan_quiz(
            due_keys,
            last_types,
            min_questions=settings["quiz_min_questions"],
            max_questions=settings["quiz_max_questions"],
            max_per_concept=settings["quiz_max_per_concept"],
        )
        concepts_payload: dict[str, dict] = {}
        concept_titles: dict[str, str] = {}
        for slot in slots:
            key = slot["concept_key"]
            if key in concepts_payload:
                continue
            node = self._node(item["item_id"], key)
            concept_titles[key] = node["title"]
            primary_excerpt, multi_excerpts = self._collect_excerpts(
                item["item_id"], node, QUIZ_EXCERPT_LIMIT
            )
            rows = self.store.reviews_for(key)
            recent_prompts: list[str] = []
            for row in rows[-3:]:
                probe = row.get("probe") or {}
                if isinstance(probe, dict) and isinstance(probe.get("questions"), list):
                    for q in probe["questions"]:
                        if isinstance(q, dict) and q.get("prompt"):
                            recent_prompts.append(q["prompt"])
                elif isinstance(probe, dict) and probe.get("prompt"):
                    recent_prompts.append(probe["prompt"])
            last_review = None
            if rows:
                delta = rows[-1]["delta"]
                last_review = {
                    "rating": delta["rating"],
                    "failure_reason": delta["failure_reason"],
                    "observed": delta["observed"],
                }
            entry = {
                "title": node["title"],
                "principle": node["principle"],
                "examples": node["examples"],
                "angles": node["angles"],
                "source_excerpt": primary_excerpt,
                "recent_prompts": recent_prompts[-6:],
                "last_review": last_review,
            }
            if multi_excerpts:
                entry["source_excerpts"] = multi_excerpts
            concepts_payload[key] = entry
        payload = {
            "item_id": item["item_id"],
            "title": item["title"],
            "concepts": concepts_payload,
            "slots": slots,
        }
        try:
            result = call_skill(self.llm, "quiz", payload, lambda raw: validate_quiz(raw, slots), 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't start the quiz: {exc}")

        questions = quiz_map.finalize_questions(result["questions"], slots, concept_titles, rng=self._rng)
        quiz_state = {"questions": questions, "current_index": 0, "answers": []}
        q_text = self._format_question(questions[0], 1, len(questions))
        noun = "question" if len(questions) == 1 else "questions"
        if prefix:
            intro = f"{prefix}\n\nNow for your spaced-repetition review — {len(questions)} {noun} from topics you studied earlier."
        else:
            intro = f"Quick review — {len(questions)} {noun} from topics you studied earlier."
        body = f"{intro}\n\n{q_text}"
        self.store.save_pending(
            {
                "item_id": item["item_id"],
                "bite_id": secrets.token_hex(4),
                "concept_key": questions[0]["concept_key"],
                "kind": "quiz",
                "pending_phase": "quizzing",
                "transcript": [],
                "probe": None,
                "answer": None,
                "last_outbound": q_text,
                "quiz": quiz_state,
                "done_at": None,
            }
        )
        item["phase"] = "QUIZZING"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _grade_quiz_answer(self, item, text: str) -> str:
        pending = self.store.pending(item["item_id"])
        quiz = pending["quiz"]
        questions = quiz["questions"]
        idx = quiz["current_index"]
        question = questions[idx]
        parsed = quiz_map.parse_answer(text, question)
        if parsed is None:
            if question["question_type"] == "mcq":
                return self._with_session(item, "Please answer A, B, C, or D.")
            return self._with_session(item, "Please answer True or False (T / F).")

        is_correct = parsed == question["correct"]
        quiz["answers"].append(
            {
                "index": question["index"],
                "concept_key": question["concept_key"],
                "question_type": question["question_type"],
                "given": parsed,
                "correct": is_correct,
            }
        )
        shown = quiz_map.display_answer(question["correct"], question["question_type"])
        if is_correct:
            feedback = f"✓ Correct ({shown}). {question['explanation']}"
        else:
            feedback = f"✗ Not quite — the answer is {shown}. {question['explanation']}"

        if idx + 1 < len(questions):
            quiz["current_index"] = idx + 1
            next_q = questions[idx + 1]
            next_text = self._format_question(next_q, idx + 2, len(questions))
            pending["concept_key"] = next_q["concept_key"]
            pending["quiz"] = quiz
            pending["last_outbound"] = next_text
            self.store.save_pending(pending)
            return self._with_session(item, f"{feedback}\n\n{next_text}")

        return self._finish_quiz(item, pending, quiz, feedback)

    def _finish_quiz(self, item, pending, quiz: dict, feedback: str) -> str:
        now = self.now()
        scheduler = self._scheduler()
        questions = quiz["questions"]
        answers = quiz["answers"]

        concept_order: list[str] = []
        by_concept_answers: dict[str, list[dict]] = {}
        by_concept_questions: dict[str, list[dict]] = {}
        for q in questions:
            key = q["concept_key"]
            if key not in by_concept_questions:
                concept_order.append(key)
                by_concept_questions[key] = []
                by_concept_answers[key] = []
            by_concept_questions[key].append(q)
        for ans in answers:
            by_concept_answers[ans["concept_key"]].append(ans)

        summary_lines = [
            f"Quiz complete: {sum(1 for a in answers if a['correct'])}/{len(questions)} correct."
        ]
        missed: list[dict] = []

        for key in concept_order:
            c_answers = by_concept_answers[key]
            c_questions = by_concept_questions[key]
            correct_count = sum(1 for a in c_answers if a["correct"])
            total_count = len(c_answers)
            rating, failure_reason = quiz_map.rate_concept(correct_count, total_count)

            card_row = self.store.card(key)
            card = Card.from_json(card_row["card_json"]) if card_row["card_json"] else Card()
            reviewed, review_log = scheduler.review_card(card, Rating[rating.capitalize()], review_datetime=now)
            retrievability = scheduler.get_card_retrievability(reviewed, now)
            card_row["card_json"] = reviewed.to_json()
            card_row["mastery_probability"] = retrievability
            card_row["last_rating"] = rating
            card_row["last_probe_type"] = c_answers[-1]["question_type"]
            self.store.save_card(card_row)

            delta = {
                "concept_key": key,
                "rating": rating,
                "failure_reason": failure_reason,
                "observed": f"Quiz: {correct_count}/{total_count} correct.",
            }
            reply_summary = ", ".join(
                f"Q{a['index'] + 1}:{a['given']}({'ok' if a['correct'] else 'miss'})"
                for a in c_answers
            )
            self.store.insert_review(
                {
                    "item_id": item["item_id"],
                    "concept_key": key,
                    "probe": {
                        "mode": "quiz",
                        "questions": [
                            {
                                "question_type": q["question_type"],
                                "prompt": q["prompt"],
                                "choices": q["choices"],
                                "correct": q["correct"],
                            }
                            for q in c_questions
                        ],
                    },
                    "reply": reply_summary,
                    "transcript": [],
                    "lesson_overlap": 0.0,
                    "rubric": {
                        "mode": "quiz",
                        "correct": correct_count,
                        "total": total_count,
                        "results": c_answers,
                    },
                    "downgrades": [],
                    "delta": delta,
                    "review_log_json": review_log.to_json(),
                    "created_at": now,
                }
            )
            days = max(1, round((reviewed.due - now).total_seconds() / 86400))
            unit = "day" if days == 1 else "days"
            title = c_questions[0]["concept_title"]
            summary_lines.append(
                f"• {title}: {rating} ({correct_count}/{total_count}) → next review in {days} {unit}"
            )
            if rating == "again":
                missed.append({"concept_key": key, "title": title})

        strategy = self._strategy(item)
        if strategy.due_reviews:
            rem = len(strategy.due_reviews)
            noun = "review is" if rem == 1 else "reviews are"
            closing = f"{rem} more {noun} still due. Another round, a new bite, or wrap this session up for the day?"
        elif strategy.today is not None:
            closing = "All reviews done for today! Another bite in this session, or wrap this session up for the day?"
        else:
            closing = "Reviews done — this session is caught up! Wrap this session up for the day?"
        summary_lines.append(closing)
        summary_body = "\n".join(summary_lines)

        meta: dict = {}
        if missed:
            meta["missed"] = missed
        if strategy.due_reviews:
            meta["more_due"] = len(strategy.due_reviews)

        pending["pending_phase"] = "bite_done"
        pending["probe"] = meta or None
        pending["answer"] = None
        pending["quiz"] = None
        pending["done_at"] = now
        pending["last_outbound"] = summary_body
        self.store.save_pending(pending)
        item["phase"] = "BITE_DONE"
        self.store.save_item_flags(item)
        return self._with_session(item, f"{feedback}\n\n{summary_body}")

    def _format_question(self, question: dict, number: int, total: int) -> str:
        header = f"Question {number} of {total} · {question['concept_title']}"
        if question["question_type"] == "mcq":
            options = "\n".join(
                f"{label}) {choice}"
                for label, choice in zip(quiz_map.MCQ_LABELS, question["choices"])
            )
            return f"{header}\n{question['prompt']}\n\n{options}\n\nReply A, B, C, or D."
        return f"{header}\nTrue or False: {question['prompt']}\n\nReply True or False (T / F)."

    def _no_quiz_due_message(self, item) -> str:
        dues = []
        for node in self.store.nodes(item["item_id"]):
            card = self.store.card(node["concept_key"])
            if card and card["card_json"]:
                dues.append(Card.from_json(card["card_json"]).due)
        if dues:
            nxt = min(dues)
            return f"No reviews are due right now. Next review {iso(nxt)}."
        return "No concepts to quiz yet. Start with today to study a learning bite."

    # --- strategy ---

    def _strategy(self, item):
        self._refresh_retrievability(item)
        nodes = self.store.nodes(item["item_id"])
        edges = self.store.edges(item["item_id"])
        node_objs = [
            Node(n["concept_key"], n["title"], n["principle"], n["source_spans"]) for n in nodes
        ]
        edge_objs = [Edge(e["src"], e["dst"]) for e in edges]
        section_order = self.mapper.section_order_map(item["item_id"])
        topo = graph.topological_keys(node_objs, edge_objs, section_order)
        cards = []
        for node in nodes:
            row = self.store.card(node["concept_key"])
            if row and row["card_json"]:
                fsrs_card = Card.from_json(row["card_json"])
                cards.append(
                    CardView(
                        node["concept_key"],
                        row["mastery_probability"] if row["mastery_probability"] is not None else 0.0,
                        fsrs_card.due,
                        row["last_rating"],
                    )
                )
        return select(
            node_keys=[n["concept_key"] for n in nodes],
            edges=[(e["src"], e["dst"]) for e in edges],
            topo=topo,
            cards=cards,
            diagnostic_queue=item["diagnostic_queue"] or [],
            descendant_count={},
            desired_retention=self.store.settings()["desired_retention"],
            day_end=self._day_end(),
        )

    def _refresh_retrievability(self, item) -> None:
        scheduler = self._scheduler()
        now = self.now()
        for node in self.store.nodes(item["item_id"]):
            row = self.store.card(node["concept_key"])
            if row and row["card_json"]:
                card = Card.from_json(row["card_json"])
                row["mastery_probability"] = scheduler.get_card_retrievability(card, now)
                self.store.save_card(row)

    def _scheduler(self) -> Scheduler:
        settings = self.store.settings()
        return Scheduler(
            desired_retention=settings["desired_retention"],
            learning_steps=(),
            relearning_steps=(),
            enable_fuzzing=settings["enable_fuzzing"],
        )

    # --- presentation ---

    def _scope_question(self, item) -> str:
        item_id = item["item_id"]
        all_sources = self.store.sources(item_id)
        if not all_sources:
            return "This topic has no sources yet. Add documents with add <path_or_url>."

        targets = self._scope_targets(item_id)
        if len(targets) == 1 and len(all_sources) == 1:
            src = targets[0]
            sections = self.store.sections(item_id, source_id=src["source_id"])
            top = [s for s in sections if s["parent_id"] is None and s["section_id"] != "0"]
            lines = [f"{len(top)} top-level sections, {len(sections)} sections in total:"]
            lines.extend(f"{s['section_id']} {s['label']}" for s in sections)
            if src["scope"] is not None and item["phase"] == "SCOPING":
                lines.append("Mapping has not finished.")
                return "\n".join(lines)
            calls = sum(len(chunk_text(s["text"])) for s in sections)
            if len(sections) == 1:
                lines.append("This document has no outline, so a focus has to be described in words.")
            lines.append(f"The whole document is {calls} mapping calls, {self.mapper.estimate(calls)}.")
            lines.append("Whole document, or a subset.")
            return "\n".join(lines)

        if len(targets) == 1:
            # Adding one new source to an existing multi-source topic.
            src = targets[0]
            sections = self.store.sections(item_id, source_id=src["source_id"])
            top = [s for s in sections if s["parent_id"] is None and s["section_id"] != "0"]
            lines = [
                f"New source [{src['source_id']}] {src['title']} ({len(top)} top-level sections, {len(sections)} sections in total):"
            ]
            lines.extend(f"{s['section_id']} {s['label']}" for s in sections)
            calls = sum(len(chunk_text(s["text"])) for s in sections)
            if len(sections) == 1:
                lines.append("This document has no outline, so a focus has to be described in words.")
            lines.append(
                f"The whole document is {calls} mapping calls, {self.mapper.estimate(calls)}. "
                "Previously mapped sources stay cached."
            )
            lines.append("Whole document, or a subset.")
            return "\n".join(lines)

        # Multiple sources awaiting scoping.
        lines = [f"{len(targets)} sources in this topic:"]
        total_calls = 0
        all_scoped = all(src["scope"] is not None for src in targets)
        for src in targets:
            secs = self.store.sections(item_id, source_id=src["source_id"])
            src_calls = sum(len(chunk_text(s["text"])) for s in secs)
            total_calls += src_calls
            lines.append(f"[{src['source_id']}] {src['title']} ({len(secs)} sections, {src_calls} calls):")
            for sec in secs:
                lines.append(f"  {src['source_id']}:{sec['section_id']} {sec['label']}")
        if all_scoped and item["phase"] == "SCOPING":
            lines.append("Mapping has not finished.")
            return "\n".join(lines)
        lines.append(f"The whole topic is {total_calls} mapping calls, {self.mapper.estimate(total_calls)}.")
        lines.append("Whole topic, or a subset (e.g. s1:3 s2:whole, names, or a description).")
        return "\n".join(lines)

    def _draft_message(self, item_id: str, grouped: dict[str, list[str]]) -> str:
        all_sources = self.store.sources(item_id)
        if len(all_sources) == 1 and len(grouped) == 1:
            sid, ids = next(iter(grouped.items()))
            sections = {s["section_id"]: s for s in self.store.sections(item_id, source_id=sid)}
            labels = ", ".join(f"{sec_id} {sections[sec_id]['label']}" for sec_id in ids if sec_id in sections)
            calls = sum(len(chunk_text(sections[sec_id]["text"])) for sec_id in ids if sec_id in sections)
            return f"I'd map: {labels}.\nThat is {len(ids)} sections, {calls} mapping calls, {self.mapper.estimate(calls)}."

        by_src = {src["source_id"]: src for src in all_sources}
        parts = []
        total_sections = 0
        total_calls = 0
        for sid, ids in grouped.items():
            src = by_src.get(sid)
            if src is None:
                continue
            sections = {s["section_id"]: s for s in self.store.sections(item_id, source_id=sid)}
            labels = ", ".join(f"{sec_id} {sections[sec_id]['label']}" for sec_id in ids if sec_id in sections)
            total_sections += len(ids)
            total_calls += sum(len(chunk_text(sections[sec_id]["text"])) for sec_id in ids if sec_id in sections)
            parts.append(f"[{sid}] {src['title']}: {labels}")
        body = "\n".join(parts)
        return (
            f"I'd map:\n{body}\n"
            f"That is {total_sections} sections, {total_calls} mapping calls, {self.mapper.estimate(total_calls)}."
        )

    def _mapping_message(self, item) -> str:
        nodes = self.store.nodes(item["item_id"])
        sources = self.mapper.scoped_sources(item["item_id"])
        met = []
        for node in nodes:
            card = self.store.card(node["concept_key"])
            if card and card["card_json"]:
                met.append(f"{card['title']} ({node['concept_key']})")
        queue = item["diagnostic_queue"] or []
        met_line = "Already met: " + ", ".join(met) if met else "None of these are already in your memory."
        src_note = f" across {len(sources)} sources" if len(sources) > 1 else ""
        return f"Mapped {len(nodes)} concepts{src_note}. {met_line} Diagnostic queue: {len(queue)}."

    def _idle_message(self, item, strategy) -> str:
        if strategy.new_route and strategy.blockers:
            parts = [f"{key} is next due {iso(due)}" for key, due in strategy.blockers]
            return "Blocked. " + "; ".join(parts) + "."
        dues = []
        for node in self.store.nodes(item["item_id"]):
            card = self.store.card(node["concept_key"])
            if card and card["card_json"]:
                dues.append(Card.from_json(card["card_json"]).due)
        if dues:
            nxt = min(dues)
            return f"This session is caught up. Next review {iso(nxt)}."
        return "This session is caught up."

    def _current_body(self, item) -> str:
        pending = self.store.pending(item["item_id"])
        if pending is not None:
            return pending["last_outbound"]
        if item["phase"] == "SCOPING":
            return self._scope_question(item)
        if item["phase"] == "SYLLABUS_ACTIVE":
            if self._closed(item):
                return "Focused (wrapped for today). another opens the next idea anyway."
            return "Focused. today opens the next idea."
        return "Focused."

    def _morning_turn(self, item) -> str:
        pending = self.store.pending(item["item_id"])
        if item["phase"] == "SCOPING":
            return self._with_session(item, self._scope_question(item))
        if self._closed(item):
            return self._with_session(item, "Wrapped for today.")
        if pending is not None and item["phase"] in {"DISCUSSING", "QUIZZING", "CHECKING", "AWAITING_REPLY", "BITE_DONE"}:
            return self._with_session(item, pending["last_outbound"])
        if item["phase"] == "SYLLABUS_ACTIVE":
            return self._open_today(item)
        return self._with_session(item, self._current_body(item))

    def _reminder(self, focused: str | None) -> str:
        parked = []
        due_lines = []
        for item in self.store.items():
            if item["item_id"] == focused or item["phase"] == "STOPPED":
                continue
            if item["hidden_until"] is not None:
                continue
            pending = self.store.pending(item["item_id"])
            identity = self._identity(item, force_parked=pending is not None)
            if pending is not None:
                parked.append(identity)
                continue
            count = self._due_count(item)
            if count:
                due_lines.append(f"{identity} · {count} due")
        if not parked and not due_lines:
            return ""
        lines = ["Good morning."]
        if parked:
            lines.append("Parked:")
            lines.extend(parked)
        if due_lines:
            lines.append("Due:")
            lines.extend(due_lines)
        return "\n".join(lines)

    def _sessions_text(self) -> str:
        focus_id = self.store.focus()
        lines = []
        outside = 0
        active_keys = set()
        for item in self.store.items():
            if item["phase"] != "STOPPED":
                active_keys.update(node["concept_key"] for node in self.store.nodes(item["item_id"]))
            pending = self.store.pending(item["item_id"])
            parked = pending is not None and item["item_id"] != focus_id
            label = self._identity(item, force_parked=parked)
            due = self._due_count(item) if item["phase"] != "STOPPED" else 0
            src_count = len(self.store.sources(item["item_id"]))
            src_tag = f" · {src_count} sources" if src_count != 1 else ""
            focused = " focused" if item["item_id"] == focus_id else ""
            lines.append(f"{label}{src_tag} · {due} due{focused}")
        end = self._day_end()
        for card in self.store.cards():
            if not card["card_json"] or card["concept_key"] in active_keys:
                continue
            fsrs_card = Card.from_json(card["card_json"])
            if fsrs_card.due < end:
                outside += 1
        lines.append(f"Due outside active routes: {outside}")
        return "\n".join(lines)

    def _due_count(self, item) -> int:
        end = self._day_end()
        count = 0
        for node in self.store.nodes(item["item_id"]):
            card = self.store.card(node["concept_key"])
            if card and card["card_json"] and Card.from_json(card["card_json"]).due < end:
                count += 1
        return count

    def _identity(self, item, force_parked: bool = False) -> str:
        return f"{item['title']} · {item['item_id']} · {self._label(item, force_parked)}"

    def _label(self, item, force_parked: bool = False) -> str:
        if item["phase"] == "STOPPED":
            label = "stopped"
        elif item["hidden_until"] is not None:
            label = "snoozed"
        elif item["day_closed_until"] is not None:
            label = "wrapped"
        elif item["phase"] == "SYLLABUS_ACTIVE" and self._is_caught_up(item):
            label = "caught up"
        else:
            label = PHASE_LABEL[item["phase"]]
        pending = self.store.pending(item["item_id"])
        if force_parked or (pending is not None and self.store.focus() != item["item_id"]):
            label += " · parked"
        return label

    def _is_caught_up(self, item) -> bool:
        if not self.store.nodes(item["item_id"]):
            return False
        strategy = self._strategy(item)
        return strategy.today is None and not strategy.blockers

    def _session_line(self, item, parked: bool = False) -> str:
        label = self._label(item, force_parked=parked)
        return f"Session: {item['title']} · {item['item_id']} · {label}"

    def _with_session(self, item, body: str, parked: bool = False) -> str:
        return f"{self._session_line(item, parked=parked)}\n{body}"

    def _refuse(self, item) -> str:
        hint = APPLIES.get(item["phase"], "sessions")
        return self._with_session(item, f"That does not apply now. You can: {hint}.")

    def _park(self, bite_id: str | None, snooze: bool) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] == "STOPPED":
                return self._refuse(item)
            if snooze:
                item["hidden_until"] = self._day_end()
                self.store.save_item_flags(item)
            self.store.set_focus(None)
            if snooze:
                body = "Parked, no check recorded. I'll offer it back tomorrow morning."
            else:
                body = "Parked where you left it, no check recorded."
            return self._with_session(item, body, parked=True)

    def _require_focus(self, bite_id: str | None):
        self._expire_all()
        focus_id = self.store.focus()
        if not focus_id:
            return "No session is focused.\n" + self._sessions_text()
        item = self.store.item(focus_id)
        if bite_id is not None and not self._bite_current(item, bite_id):
            return "That bite has moved on."
        return item

    def _bite_current(self, item, bite_id: str) -> bool:
        pending = self.store.pending(item["item_id"])
        return pending is not None and pending["bite_id"] == bite_id

    def _expire_all(self) -> None:
        for item in self.store.items():
            self._expire(item)

    def _expire(self, item) -> None:
        now = self.now()
        changed = False
        if item["hidden_until"] is not None and now >= item["hidden_until"]:
            item["hidden_until"] = None
            changed = True
        if item["day_closed_until"] is not None and now >= item["day_closed_until"]:
            item["day_closed_until"] = None
            changed = True
        if item["phase"] == "BITE_DONE":
            pending = self.store.pending(item["item_id"])
            if pending is not None:
                ts = pending.get("done_at")
                if ts is None:
                    reviews = self.store.reviews_for(pending["concept_key"])
                    if reviews:
                        ts = reviews[-1]["created_at"]
                if ts is not None:
                    settings = self.store.settings()
                    if now >= day_end(ts, settings["timezone"], settings["day_rollover_hour"]):
                        item["phase"] = "SYLLABUS_ACTIVE"
                        self.store.clear_pending(item["item_id"])
                        changed = True
        if changed:
            self.store.save_item_flags(item)

    def _closed(self, item) -> bool:
        return item["day_closed_until"] is not None and self.now() < item["day_closed_until"]

    def _day_end(self):
        settings = self.store.settings()
        return day_end(self.now(), settings["timezone"], settings["day_rollover_hour"])

    def _node(self, item_id: str, concept_key: str) -> dict | None:
        for node in self.store.nodes(item_id):
            if node["concept_key"] == concept_key:
                return node
        return None

    def _allocate_id(self, base: str) -> str:
        if not self.store.item_id_taken(base):
            return base
        number = 2
        while True:
            suffix = f"_{number}"
            candidate = f"{base[: 32 - len(suffix)]}{suffix}"
            if not self.store.item_id_taken(candidate):
                return candidate
            number += 1
