"""CLI finite-state machine for the learning loop."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from fsrs import Card, Rating, Scheduler

from prometeo import bm25, graph, judge_map, scope as scope_mod
from prometeo.graph import ChunkOutput, Node
from prometeo.ingest import load_bundle
from prometeo.skills import (
    SkillFailure,
    call_skill,
    probe_rotates,
    validate_cartographer,
    validate_judge,
    validate_open_coach,
    validate_probe,
    validate_scope,
)
from prometeo.store import Store
from prometeo.strategist import CardView, initial_diagnostic_queue, select
from prometeo.textutil import (
    END_QUESTION,
    FORK_LINE,
    chunk_text,
    content_hash,
    item_id_base,
    rouge_l_f1,
    text_hash,
)
from prometeo.timeutil import day_end, iso

PHASE_LABEL = {
    "SCOPING": "scoping",
    "SYLLABUS_ACTIVE": "syllabus active",
    "DISCUSSING": "discussing",
    "AWAITING_REPLY": "awaiting reply",
    "BITE_DONE": "bite done",
    "STOPPED": "stopped",
}

APPLIES = {
    "SCOPING": "scope, today, pause, snooze, stop",
    "SYLLABUS_ACTIVE": "today, another, review, scope, wrap, pause, snooze, stop",
    "DISCUSSING": "reply, test, today, pause, snooze, stop",
    "AWAITING_REPLY": "reply, test, today, pause, snooze, stop",
    "BITE_DONE": "another, review, wrap, today, scope, pause, snooze, stop",
}


class Runner:
    def __init__(self, store: Store, llm, now=None, progress=None):
        self.store = store
        self.llm = llm
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._pending_map_id = None
        self.deferred_job = None
        self._report = progress or (lambda _message: None)

    def now(self) -> datetime:
        value = self._now() if callable(self._now) else self._now
        if value.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return value.astimezone(timezone.utc)

    def ingest(self, path: str, data: bytes | None = None) -> str:
        with self.store.transaction():
            if data is None:
                data = open(path, "rb").read()
            digest = content_hash(data)
            existing = self.store.item_by_hash(digest)
            if existing:
                return f"This document is already enrolled as {existing['item_id']}. use {existing['item_id']}"
            bundle = load_bundle(path, data)
            item_id = self._allocate_id(item_id_base(bundle.title))
            self.store.insert_item(item_id, bundle.title, digest)
            self.store.insert_sections(item_id, bundle.sections)
            self.store.set_focus(item_id)
            item = self.store.item(item_id)
            return self._with_session(item, self._scope_question(item))

    def scope(self, answer: str, bite_id: str | None = None, defer_map: bool = False) -> str:
        self._pending_map_id = None
        self.deferred_job = None
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] in {"DISCUSSING", "AWAITING_REPLY"}:
                return self._refuse(item)
            if item["phase"] == "STOPPED":
                return self._refuse(item)
            text = self._handle_scope(item, answer)
            map_id = self._pending_map_id
            self._pending_map_id = None
        if map_id and defer_map:
            item = self.store.item(map_id)
            total = len(self._map_parts(item))
            self.deferred_job = {"kind": "map", "item_id": map_id, "total": total}
            return self._with_session(
                item,
                f"Mapping {total} {'part' if total == 1 else 'parts'} in the background, "
                f"{self._estimate(total)}. I'll send the concept map when it's done.",
            )
        if map_id:
            return self._map(self.store.item(map_id))
        return text

    def map_item(self, item_id: str) -> str:
        item = self.store.item(item_id)
        if item is None:
            return f"No session named {item_id}."
        if item["phase"] not in {"SCOPING", "SYLLABUS_ACTIVE", "BITE_DONE"} or item["scope"] is None:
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
            if phase == "DISCUSSING":
                return self._with_session(item, self.store.pending(item["item_id"])["last_outbound"])
            if phase == "AWAITING_REPLY":
                return self._awaiting(item, retry=True)
            if phase == "BITE_DONE":
                return self._with_session(item, self.store.pending(item["item_id"])["last_outbound"])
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
            if phase == "AWAITING_REPLY":
                return self._judge(item, text)
            return self._refuse(item)

    def test(self, bite_id: str | None = None) -> str:
        with self.store.transaction():
            item = self._require_focus(bite_id)
            if isinstance(item, str):
                return item
            self._expire(item)
            if item["phase"] == "DISCUSSING":
                return self._probe(item)
            if item["phase"] == "AWAITING_REPLY":
                return self._awaiting(item, retry=True)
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
            item["phase"] = "SCOPING" if item["scope"] is None else "SYLLABUS_ACTIVE"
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
        """What the host agent may know about this store. Never the probe's expected points."""
        focus_id = self.store.focus()
        focus = None
        allowed = ["ingest", "sessions", "use", "resume"]
        if focus_id:
            item = self.store.item(focus_id)
            pending = self.store.pending(focus_id)
            concept = None
            if pending is not None:
                node = self._node(focus_id, pending["concept_key"])
                if node is not None:
                    concept = {
                        "concept_key": node["concept_key"],
                        "title": node["title"],
                        "principle": node["principle"],
                    }
            phase = item["phase"]
            probe = None
            if phase == "AWAITING_REPLY" and pending is not None and pending["probe"]:
                probe = pending["probe"]["prompt"]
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
                "probe": probe,
                "scope_question": self._scope_question(item)[:1_500] if phase == "SCOPING" else None,
            }
            allowed = [event.strip() for event in APPLIES.get(phase, "").split(",") if event.strip()]
            if phase == "AWAITING_REPLY":
                allowed = ["answer" if event == "reply" else event for event in allowed]
            if phase == "STOPPED":
                allowed = ["resume", "sessions", "use"]
        others = [
            {
                "item_id": item["item_id"],
                "title": item["title"],
                "label": self._light_label(item),
                "due": self._due_count(item) if item["phase"] != "STOPPED" else 0,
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
        if item["phase"] in {"DISCUSSING", "AWAITING_REPLY"}:
            return "reply"
        return None

    # --- scope and mapping ---

    def _handle_scope(self, item, answer: str) -> str:
        sections = self.store.sections(item["item_id"])
        lowered = answer.strip().lower()
        if lowered in {"subset", "a subset"}:
            return self._with_session(item, "Which part? Section numbers, names, or a short description.")
        if lowered == "change":
            item["scope_draft"] = None
            self.store.save_item_flags(item)
            return self._with_session(item, self._scope_question(item))
        if lowered in {"whole", "whole document"}:
            self._arm_map(item, {"mode": "whole", "section_ids": [s["section_id"] for s in sections], "query": ""})
            return ""
        if self._confirms_draft(item, answer, sections):
            if item["scope_draft"] is not None:
                self._arm_map(item, item["scope_draft"])
                return ""
            if item["scope"] is not None and item["phase"] == "SCOPING":
                self._pending_map_id = item["item_id"]
                return ""
            return self._with_session(item, "Nothing is waiting to confirm.\n" + self._scope_question(item))
        kind, ids = scope_mod.classify(answer, sections)
        if kind == "empty":
            return self._with_session(item, self._scope_question(item))
        if kind == "description":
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
            chosen = [sid for sid in resolved["section_ids"] if sid in known]
            ids = scope_mod.expand([s["section_id"] for s in sections], chosen)
            if not ids:
                return self._with_session(item, "That didn't match any section. Still scoping.")
        elif kind == "numbers" and not ids:
            return self._with_session(item, "None of those section numbers are in the outline.")
        if not ids:
            return self._with_session(item, self._scope_question(item))
        mode = "whole" if kind == "whole" else "focus"
        query = "" if mode == "whole" else answer.strip()
        item["scope_draft"] = {"mode": mode, "section_ids": ids, "query": query}
        self.store.save_item_flags(item)
        return self._with_session(item, self._draft_message(item, ids))

    def _arm_map(self, item, scope: dict) -> None:
        item["scope"] = scope
        item["scope_draft"] = None
        self.store.save_item_flags(item)
        self._pending_map_id = item["item_id"]

    def _confirms_draft(self, item, answer: str, sections) -> bool:
        if scope_mod.is_yes(answer):
            return True
        draft = item.get("scope_draft")
        if not draft:
            return False
        kind, ids = scope_mod.classify(answer, sections)
        if kind == "empty":
            return True
        return kind == "whole" and draft.get("mode") == "whole"

    def _map_parts(self, item) -> list:
        by_id = {s["section_id"]: s for s in self.store.sections(item["item_id"])}
        selected = [by_id[sid] for sid in item["scope"]["section_ids"] if sid in by_id]
        return [(section, index, chunk) for section in selected for index, chunk in enumerate(chunk_text(section["text"]))]

    def _estimate(self, calls: int) -> str:
        elapsed = sorted(
            row["elapsed_ms"]
            for row in self.store.model_calls()
            if row["skill"] == "cartographer" and row["ok"] and row["elapsed_ms"]
        )
        per_call = elapsed[len(elapsed) // 2] / 1000 if elapsed else 30.0
        minutes = max(1, round(calls * per_call / 60))
        return f"about {minutes} {'minute' if minutes == 1 else 'minutes'}"

    def _map(self, item) -> str:
        sections = self.store.sections(item["item_id"])
        by_id = {s["section_id"]: s for s in sections}
        expected_scope = item["scope"]
        expected_phase = item["phase"]
        parts = self._map_parts(item)
        part = "part" if len(parts) == 1 else "parts"
        self._report(f"Mapping started. {len(parts)} {part}.")
        calls: list[ChunkOutput] = []
        emitted: list[dict] = []
        try:
            for done, (section, index, chunk) in enumerate(parts, start=1):
                output = self._cartographer_chunk(item, section, index, chunk, emitted)
                calls.append(output)
                for node in output.nodes:
                    cleaned = graph.clean_node_fields(node)
                    if cleaned:
                        emitted.append({**cleaned, "section_id": section["section_id"]})
                self._report(f"Mapped {done} of {len(parts)}.")
        except SkillFailure as exc:
            return self._with_session(item, f"Mapping stopped: {exc}. The scope is saved; confirm again to resume.")
        section_order = {s["section_id"]: s["order"] for s in sections}
        nodes, edges, drops = graph.merge_calls(calls, section_order)
        gaps = [node for node in nodes if node.material_gaps]
        if gaps:
            self._report(f"Repairing {len(gaps)} concepts.")
        for node in gaps:
            try:
                self._repair(item, node, by_id)
            except SkillFailure as exc:
                return self._with_session(item, f"Mapping stopped: {exc}. The scope is saved; confirm again to resume.")
        self._report("Building the concept graph.")
        with self.store.transaction():
            current = self.store.item(item["item_id"])
            if current["phase"] != expected_phase or current["scope"] != expected_scope:
                return self._with_session(
                    current,
                    "Mapping finished, but this session changed while it ran, so the map was not saved.",
                )
            self.store.log_cycles(item["item_id"], drops, self.now())
            self._persist_dag(current, nodes, edges, section_order)
            current["phase"] = "SYLLABUS_ACTIVE"
            self.store.save_item_flags(current)
            return self._with_session(current, self._mapping_message(current))

    def _cartographer_chunk(self, item, section, index, chunk, emitted) -> ChunkOutput:
        digest = text_hash(chunk)
        cached = self.store.chunk_output(item["item_id"], section["section_id"], index, digest)
        known_ids, matrix_ids, payload_known, payload_matrix = self._vocab(item, section["section_id"], chunk, emitted)
        if cached is None:
            payload = {
                "mode": "map",
                "item_id": item["item_id"],
                "title": item["title"],
                "section": {
                    "section_id": section["section_id"],
                    "label": section["label"],
                    "chunk": index,
                    "text": chunk,
                },
                "repair": None,
                "known_keys": payload_known,
                "matrix_keys": payload_matrix,
                "artifacts": [],
            }
            cached = call_skill(self.llm, "cartographer", payload, validate_cartographer, 0.0)
            self.store.put_chunk_output(item["item_id"], section["section_id"], index, digest, cached)
        return ChunkOutput(
            section["section_id"],
            section["label"],
            index,
            cached["nodes"],
            cached["edges"],
            known_ids,
            matrix_ids,
        )

    def _vocab(self, item, section_id, chunk, emitted):
        same = [row for row in emitted if row["section_id"] == section_id]
        others = [row for row in emitted if row["section_id"] != section_id]
        other_ids = bm25.top_keys(chunk, [(row["concept_key"], row["principle"]) for row in others], 50)
        known_rows = same + [row for row in others if row["concept_key"] in set(other_ids)]
        known_ids = [row["concept_key"] for row in known_rows]
        known_payload = [{"concept_key": row["concept_key"], "principle": row["principle"]} for row in known_rows]
        cards = [card for card in self.store.cards() if card["concept_key"] not in set(known_ids)]
        ranked = bm25.top_keys(
            chunk,
            [(card["concept_key"], f"{card['title']} {card['principle']}") for card in cards],
            50,
        )
        by_key = {card["concept_key"]: card for card in cards}
        matrix_payload = [
            {"concept_key": key, "principle": by_key[key]["principle"]} for key in ranked if key in by_key
        ]
        return known_ids, ranked, known_payload, matrix_payload

    def _repair(self, item, node: Node, by_id: dict) -> None:
        span = node.first_span()
        section = by_id[span["section_id"]]
        chunk = chunk_text(section["text"])[span["chunk"]]
        payload = {
            "mode": "repair",
            "item_id": item["item_id"],
            "title": item["title"],
            "section": {
                "section_id": section["section_id"],
                "label": section["label"],
                "chunk": span["chunk"],
                "text": chunk,
            },
            "repair": {
                "node": {
                    "concept_key": node.concept_key,
                    "title": node.title,
                    "principle": node.principle,
                    "supporting_context": node.supporting_context,
                    "examples": node.examples,
                    "visualizations": node.visualizations,
                    "angles": node.angles,
                },
                "missing": list(node.material_gaps),
            },
            "known_keys": [],
            "matrix_keys": [],
            "artifacts": [],
        }
        result = call_skill(self.llm, "cartographer", payload, validate_cartographer, 0.0)
        graph.apply_repair(node, result["nodes"])

    def _persist_dag(self, item, nodes, edges, section_order) -> None:
        first = item["diagnostic_queue"] is None
        self.store.replace_dag(item["item_id"], nodes, edges)
        for node in nodes:
            self.store.ensure_card_row(node.concept_key, node.title, node.principle, item["item_id"])
        if first:
            strategy = self._strategy(item)
            unlocked = [key for key in strategy.new_route if key not in strategy.pruned_keys]
            # unlocked new nodes are those in new_route that select would open, recomputed via today path
            counts = graph.descendant_counts(
                [Node(n["concept_key"], n["title"], n["principle"], n["source_spans"]) for n in self.store.nodes(item["item_id"])],
                [graph.Edge(e["src"], e["dst"]) for e in self.store.edges(item["item_id"])],
            )
            # Recompute unlocked directly: no card, preds not again.
            cards = {c["concept_key"]: c for c in self.store.cards()}
            preds: dict[str, list[str]] = {n.concept_key: [] for n in nodes}
            for edge in edges:
                preds.setdefault(edge.dst, []).append(edge.src)
            unlocked_new = []
            for key in strategy.new_route:
                ok = True
                for pred in preds.get(key, []):
                    card = cards.get(pred)
                    if card is None or not card["card_json"] or card["last_rating"] == "again":
                        ok = False
                        break
                if ok:
                    unlocked_new.append(key)
            if len(edges) * 4 < len(nodes):
                counts = {}
            item["diagnostic_queue"] = initial_diagnostic_queue(
                unlocked_new=unlocked_new,
                new_route=strategy.new_route,
                descendant_count=counts,
            )
        else:
            living = {node.concept_key for node in nodes}
            item["diagnostic_queue"] = [key for key in item["diagnostic_queue"] if key in living]
        self.store.save_item_flags(item)

    # --- bites ---

    def _open_today(self, item) -> str:
        strategy = self._strategy(item)
        if strategy.today is None:
            return self._with_session(item, self._idle_message(item, strategy))
        node = self._node(item["item_id"], strategy.today.concept_key)
        return self._open_bite(item, node, strategy.today.kind)

    def _open_bite(self, item, node: dict, kind: str) -> str:
        payload = self._bite_payload(item, node, kind, "open", [])
        try:
            result = call_skill(self.llm, "bite", payload, validate_open_coach, 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't open the bite: {exc}")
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
            }
        )
        item["phase"] = "DISCUSSING"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _coach(self, item, text: str) -> str:
        pending = self.store.pending(item["item_id"])
        pending["transcript"].append({"role": "learner", "text": text})
        self.store.save_pending(pending)
        node = self._node(item["item_id"], pending["concept_key"])
        payload = self._bite_payload(item, node, pending["kind"], "coach", pending["transcript"])
        try:
            result = call_skill(self.llm, "bite", payload, validate_open_coach, 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't continue the conversation: {exc}")
        messages = result["messages"] + [FORK_LINE]
        pending["transcript"].extend({"role": "bite", "text": message} for message in messages)
        pending["last_outbound"] = "\n\n".join(messages)
        self.store.save_pending(pending)
        return self._with_session(item, pending["last_outbound"])

    def _probe(self, item) -> str:
        pending = self.store.pending(item["item_id"])
        node = self._node(item["item_id"], pending["concept_key"])
        card = self.store.card(pending["concept_key"])
        payload = self._bite_payload(item, node, pending["kind"], "probe", pending["transcript"])

        def validate(raw):
            result = validate_probe(raw)
            probe_rotates(result["probe"]["probe_type"], card["last_probe_type"] if card else None)
            return result

        try:
            result = call_skill(self.llm, "bite", payload, validate, 0.0)
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't start the check: {exc}")
        body = "\n\n".join(result["messages"] + [result["probe"]["prompt"]])
        pending["transcript"].extend({"role": "bite", "text": message} for message in result["messages"])
        pending["transcript"].append({"role": "bite", "text": result["probe"]["prompt"]})
        pending["probe"] = result["probe"]
        pending["pending_phase"] = "probe"
        pending["last_outbound"] = body
        pending["answer"] = None
        self.store.save_pending(pending)
        item["phase"] = "AWAITING_REPLY"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _awaiting(self, item, retry: bool) -> str:
        pending = self.store.pending(item["item_id"])
        if pending["answer"] is not None and retry:
            return self._grade_stored(item, pending)
        return self._with_session(item, pending["last_outbound"])

    def _judge(self, item, text: str) -> str:
        pending = self.store.pending(item["item_id"])
        if pending["answer"] is None:
            pending["answer"] = text
            self.store.save_pending(pending)
        else:
            note = "Grading the answer already stored."
            graded = self._grade_stored(item, pending)
            return graded if graded.startswith("Session:") else f"{self._session_line(item)}\n{note}\n{graded}"
        return self._grade_stored(item, pending)

    def _grade_stored(self, item, pending) -> str:
        reply = pending["answer"]
        bite_text = "\n".join(turn["text"] for turn in pending["transcript"] if turn["role"] == "bite")
        overlap = rouge_l_f1(reply, bite_text)
        node = self._node(item["item_id"], pending["concept_key"])
        payload = {
            "concept": {
                "concept_key": node["concept_key"],
                "title": node["title"],
                "principle": node["principle"],
            },
            "probe": pending["probe"],
            "transcript": [turn for turn in pending["transcript"] if turn["text"] != pending["probe"]["prompt"]],
            "reply": reply,
            "lesson_overlap": overlap,
        }
        settings = self.store.settings()
        samples = settings["judge_samples"]
        temperature = 0.0 if samples == 1 else settings["judge_temperature"]
        mapped = []
        try:
            for _ in range(samples):
                raw = call_skill(self.llm, "judge", payload, validate_judge, temperature)
                mapped.append(
                    judge_map.map_rubric(
                        rubric=raw["rubric"],
                        expected_points=pending["probe"]["expected_points"],
                        reply=reply,
                        transfer_quote=raw["transfer_quote"],
                        parroting=raw["parroting"],
                        off_topic=raw["off_topic"],
                        observed=raw["observed"],
                        kind=pending["kind"],
                        quote_match_threshold=settings["quote_match_threshold"],
                    )
                )
        except SkillFailure as exc:
            return self._with_session(item, f"Couldn't grade that answer: {exc}")
        chosen_rating = mapped[0].rating if len(mapped) == 1 else judge_map.median_rating([row.rating for row in mapped])
        chosen = next(row for row in mapped if row.rating == chosen_rating)
        if chosen.failure_reason in {"missing_idea", "off_topic"} and chosen.rating != "again":
            raise SkillFailure("rating invariant failed")
        if chosen.failure_reason == "partial" and chosen.rating != "hard":
            raise SkillFailure("rating invariant failed")
        if chosen.failure_reason == "parroting" and chosen.rating not in {"again", "hard"}:
            raise SkillFailure("rating invariant failed")
        if chosen.failure_reason is None and chosen.rating not in {"good", "easy"}:
            raise SkillFailure("rating invariant failed")
        now = self.now()
        card_row = self.store.card(pending["concept_key"])
        scheduler = self._scheduler()
        card = Card.from_json(card_row["card_json"]) if card_row["card_json"] else Card()
        reviewed, review_log = scheduler.review_card(card, Rating[chosen.rating.capitalize()], review_datetime=now)
        retrievability = scheduler.get_card_retrievability(reviewed, now)
        card_row["card_json"] = reviewed.to_json()
        card_row["mastery_probability"] = retrievability
        card_row["last_rating"] = chosen.rating
        card_row["last_probe_type"] = pending["probe"]["probe_type"]
        self.store.save_card(card_row)
        delta = {
            "concept_key": pending["concept_key"],
            "rating": chosen.rating,
            "failure_reason": chosen.failure_reason,
            "observed": chosen.observed,
        }
        self.store.insert_review(
            {
                "item_id": item["item_id"],
                "concept_key": pending["concept_key"],
                "probe": pending["probe"],
                "reply": reply,
                "transcript": pending["transcript"],
                "lesson_overlap": overlap,
                "rubric": chosen.rubric,
                "downgrades": chosen.downgrades,
                "delta": delta,
                "review_log_json": review_log.to_json(),
                "created_at": now,
            }
        )
        days = max(1, round((reviewed.due - now).total_seconds() / 86400))
        body = self._result_message(chosen, pending["probe"], days)
        pending["pending_phase"] = "bite_done"
        pending["answer"] = None
        pending["last_outbound"] = body
        self.store.save_pending(pending)
        item["phase"] = "BITE_DONE"
        self.store.save_item_flags(item)
        return self._with_session(item, body)

    def _bite_payload(self, item, node, kind, turn, transcript) -> dict:
        span = node["source_spans"][0]
        section = next(s for s in self.store.sections(item["item_id"]) if s["section_id"] == span["section_id"])
        excerpt = chunk_text(section["text"])[span["chunk"]]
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
        return {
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
            "source_excerpt": {"section_id": span["section_id"], "label": span["label"], "text": excerpt},
            "prerequisites": preds,
            "last_probe_type": card["last_probe_type"] if card else None,
            "last_review": last_review,
            "artifacts": [],
            "transcript": transcript,
        }

    def _result_message(self, chosen, probe, days: int) -> str:
        lines = [chosen.observed]
        if chosen.rating in {"again", "hard"}:
            missed = [
                point["point"]
                for point in probe["expected_points"]
                if chosen.rubric[point["criterion"]]["verdict"] in {"partial", "no"}
            ]
            if missed:
                lines.append("What the check was looking for:")
                lines.extend(f"- {point}" for point in missed)
        unit = "day" if days == 1 else "days"
        lines.append(f"Next review in {days} {unit}.")
        lines.append(END_QUESTION)
        return "\n".join(lines)

    # --- strategy ---

    def _strategy(self, item):
        self._refresh_retrievability(item)
        nodes = self.store.nodes(item["item_id"])
        edges = self.store.edges(item["item_id"])
        node_objs = [
            Node(n["concept_key"], n["title"], n["principle"], n["source_spans"]) for n in nodes
        ]
        edge_objs = [graph.Edge(e["src"], e["dst"]) for e in edges]
        section_order = {s["section_id"]: s["order"] for s in self.store.sections(item["item_id"])}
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
        sections = self.store.sections(item["item_id"])
        top = [s for s in sections if s["parent_id"] is None and s["section_id"] != "0"]
        lines = [f"{len(top)} top-level sections, {len(sections)} sections in total:"]
        lines.extend(f"{s['section_id']} {s['label']}" for s in sections)
        if item["scope"] is not None and item["phase"] == "SCOPING":
            lines.append("Mapping has not finished.")
            return "\n".join(lines)
        calls = sum(len(chunk_text(s["text"])) for s in sections)
        if len(sections) == 1:
            lines.append("This document has no outline, so a focus has to be described in words.")
        lines.append(f"The whole document is {calls} mapping calls, {self._estimate(calls)}.")
        lines.append("Whole document, or a subset.")
        return "\n".join(lines)

    def _draft_message(self, item, ids: list[str]) -> str:
        sections = {s["section_id"]: s for s in self.store.sections(item["item_id"])}
        labels = ", ".join(f"{sid} {sections[sid]['label']}" for sid in ids if sid in sections)
        calls = sum(len(chunk_text(sections[sid]["text"])) for sid in ids if sid in sections)
        return f"I'd map: {labels}.\nThat is {len(ids)} sections, {calls} mapping calls, {self._estimate(calls)}."

    def _mapping_message(self, item) -> str:
        nodes = self.store.nodes(item["item_id"])
        met = []
        for node in nodes:
            card = self.store.card(node["concept_key"])
            if card and card["card_json"]:
                met.append(f"{card['title']} ({node['concept_key']})")
        queue = item["diagnostic_queue"] or []
        met_line = "Already met: " + ", ".join(met) if met else "None of these are already in your memory."
        return f"Mapped {len(nodes)} concepts. {met_line} Diagnostic queue: {len(queue)}."

    def _idle_message(self, item, strategy) -> str:
        if strategy.new_route and strategy.blockers:
            parts = [
                f"{key} is next due {iso(due)}" for key, due in strategy.blockers
            ]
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
            return "Focused. today opens the next idea."
        return "Focused."

    def _morning_turn(self, item) -> str:
        pending = self.store.pending(item["item_id"])
        if item["phase"] == "SCOPING":
            return self._with_session(item, self._scope_question(item))
        if self._closed(item):
            return self._with_session(item, "Wrapped for today.")
        if pending is not None and item["phase"] in {"DISCUSSING", "AWAITING_REPLY", "BITE_DONE"}:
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
            focused = " focused" if item["item_id"] == focus_id else ""
            lines.append(f"{label} · {due} due{focused}")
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
            # The bite belongs to the local day it was judged. Once that day ends, return to the route.
            pending = self.store.pending(item["item_id"])
            if pending is not None:
                reviews = self.store.reviews_for(pending["concept_key"])
                if reviews and now >= day_end(reviews[-1]["created_at"], self.store.settings()["timezone"], self.store.settings()["day_rollover_hour"]):
                    # Only roll when the review's own day has ended. day_end(review time) is that boundary.
                    if now >= day_end(reviews[-1]["created_at"], self.store.settings()["timezone"], self.store.settings()["day_rollover_hour"]):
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
