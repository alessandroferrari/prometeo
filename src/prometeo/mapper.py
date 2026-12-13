"""Cartographer mapping, caching, cross-source linking, repair, and DAG persistence."""

from __future__ import annotations

import logging
from typing import Callable

from prometeo import bm25, graph
from prometeo.graph import ChunkOutput, Edge, Node
from prometeo.skills import SkillFailure, call_skill, validate_cartographer, validate_cartographer_link
from prometeo.store import Store
from prometeo.strategist import initial_diagnostic_queue
from prometeo.textutil import chunk_text, text_hash

log = logging.getLogger("prometeo.mapper")


class Mapper:
    def __init__(self, store: Store, llm, progress: Callable[[str], None] | None = None):
        self.store = store
        self.llm = llm
        self._report = progress or (lambda _message: None)

    def scoped_sources(self, item_id: str) -> list[dict]:
        return [
            src
            for src in self.store.sources(item_id)
            if src["scope"] is not None and src["scope"].get("section_ids")
        ]

    def section_order_map(self, item_id: str) -> dict[tuple[str, str], tuple[int, int]]:
        return {
            (sec["source_id"], sec["section_id"]): (sec["source_order"], sec["order"])
            for sec in self.store.sections(item_id)
        }

    def map_parts(self, item_id: str) -> list[tuple[dict, dict, int, str]]:
        parts: list[tuple[dict, dict, int, str]] = []
        for source in self.scoped_sources(item_id):
            sections = self.store.sections(item_id, source_id=source["source_id"])
            by_id = {s["section_id"]: s for s in sections}
            selected = [by_id[sid] for sid in source["scope"]["section_ids"] if sid in by_id]
            for section in selected:
                for index, chunk in enumerate(chunk_text(section["text"])):
                    parts.append((source, section, index, chunk))
        return parts

    def estimate(self, calls: int) -> str:
        elapsed = sorted(
            row["elapsed_ms"]
            for row in self.store.model_calls()
            if row["skill"] == "cartographer" and row["ok"] and row["elapsed_ms"]
        )
        per_call = elapsed[len(elapsed) // 2] / 1000 if elapsed else 30.0
        minutes = max(1, round(calls * per_call / 60))
        return f"about {minutes} {'minute' if minutes == 1 else 'minutes'}"

    def map_item(
        self,
        item: dict,
        *,
        strategy_fn: Callable[[dict], object],
        now_fn: Callable[[], object],
        with_session_fn: Callable[[dict, str], str],
        mapping_message_fn: Callable[[dict], str],
    ) -> str:
        item_id = item["item_id"]
        scoped = self.scoped_sources(item_id)
        all_sections = self.store.sections(item_id)
        by_key = {(s["source_id"], s["section_id"]): s for s in all_sections}
        expected_scopes = [(s["source_id"], s["scope"]) for s in self.store.sources(item_id)]
        expected_phase = item["phase"]
        parts = self.map_parts(item_id)
        multi_source = len(scoped) > 1
        part_word = "part" if len(parts) == 1 else "parts"
        self._report(f"Mapping started. {len(parts)} {part_word}.")
        calls: list[ChunkOutput] = []
        emitted: list[dict] = []
        try:
            for done, (source, section, index, chunk) in enumerate(parts, start=1):
                output = self._cartographer_chunk(
                    item, source, section, index, chunk, emitted, multi_source=multi_source
                )
                calls.append(output)
                for node in output.nodes:
                    cleaned = graph.clean_node_fields(node)
                    if cleaned:
                        emitted.append(
                            {
                                **cleaned,
                                "source_id": source["source_id"],
                                "section_id": section["section_id"],
                            }
                        )
                self._report(f"Mapped {done} of {len(parts)}.")
        except SkillFailure as exc:
            return with_session_fn(item, f"Mapping stopped: {exc}. The scope is saved; confirm again to resume.")

        section_order = self.section_order_map(item_id)
        nodes, edges, drops = graph.merge_calls(calls, section_order)

        if multi_source and len(nodes) >= 2:
            self._report("Linking concepts across sources.")
            edges, link_drops = self._link_across_sources(item, scoped, nodes, edges, section_order)
            drops.extend(link_drops)

        gaps = [node for node in nodes if node.material_gaps]
        if gaps:
            self._report(f"Repairing {len(gaps)} concepts.")
        for node in gaps:
            try:
                self._repair(item, node, by_key, multi_source=multi_source)
            except SkillFailure as exc:
                return with_session_fn(item, f"Mapping stopped: {exc}. The scope is saved; confirm again to resume.")

        self._report("Building the concept graph.")
        with self.store.transaction():
            current = self.store.item(item_id)
            current_scopes = [(s["source_id"], s["scope"]) for s in self.store.sources(item_id)]
            if current["phase"] != expected_phase or current_scopes != expected_scopes:
                return with_session_fn(
                    current,
                    "Mapping finished, but this session changed while it ran, so the map was not saved.",
                )
            self.store.log_cycles(item_id, drops, now_fn())
            self.persist_dag(current, nodes, edges, strategy_fn=strategy_fn)
            current["phase"] = "SYLLABUS_ACTIVE"
            self.store.save_item_flags(current)
            return with_session_fn(current, mapping_message_fn(current))

    def _cartographer_chunk(
        self,
        item: dict,
        source: dict,
        section: dict,
        index: int,
        chunk: str,
        emitted: list[dict],
        *,
        multi_source: bool,
    ) -> ChunkOutput:
        source_id = source["source_id"]
        digest = text_hash(chunk)
        cached = self.store.chunk_output(
            item["item_id"], section["section_id"], index, digest, source_id=source_id
        )
        known_ids, matrix_ids, payload_known, payload_matrix = self._vocab(
            source_id, section["section_id"], chunk, emitted
        )
        if cached is None:
            section_payload = {
                "section_id": section["section_id"],
                "label": section["label"],
                "chunk": index,
                "text": chunk,
            }
            if multi_source:
                section_payload["source_id"] = source_id
                section_payload["source_title"] = source["title"]
            payload = {
                "mode": "map",
                "item_id": item["item_id"],
                "title": item["title"],
                "section": section_payload,
                "repair": None,
                "known_keys": payload_known,
                "matrix_keys": payload_matrix,
                "artifacts": [],
            }
            cached = call_skill(self.llm, "cartographer", payload, validate_cartographer, 0.0)
            self.store.put_chunk_output(
                item["item_id"], section["section_id"], index, digest, cached, source_id=source_id
            )
        return ChunkOutput(
            section["section_id"],
            section["label"],
            index,
            cached["nodes"],
            cached["edges"],
            known_ids,
            matrix_ids,
            source_id=source_id,
            source_title=source["title"],
        )

    def _vocab(self, source_id: str, section_id: str, chunk: str, emitted: list[dict]):
        same = [
            row
            for row in emitted
            if row.get("source_id", "s1") == source_id and row["section_id"] == section_id
        ]
        others = [
            row
            for row in emitted
            if not (row.get("source_id", "s1") == source_id and row["section_id"] == section_id)
        ]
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

    def _link_across_sources(
        self,
        item: dict,
        scoped: list[dict],
        nodes: list[Node],
        edges: list[Edge],
        section_order: dict,
    ) -> tuple[list[Edge], list[tuple[str, str]]]:
        payload = {
            "mode": "link",
            "item_id": item["item_id"],
            "title": item["title"],
            "sources": [{"source_id": s["source_id"], "title": s["title"]} for s in scoped],
            "concepts": [
                {
                    "concept_key": node.concept_key,
                    "title": node.title,
                    "principle": node.principle,
                    "sources": list(
                        dict.fromkeys(
                            span.get("source_title") or span.get("source_id", "s1")
                            for span in node.source_spans
                        )
                    ),
                }
                for node in nodes
            ],
            "existing_edges": [
                {"src": edge.src, "dst": edge.dst, "relation": edge.relation} for edge in edges
            ],
        }
        try:
            result = call_skill(self.llm, "cartographer", payload, validate_cartographer_link, 0.0)
        except SkillFailure as exc:
            log.warning("cross-source link pass failed for %s: %s", item["item_id"], exc)
            return edges, []
        return graph.merge_link_edges(nodes, edges, result["edges"], section_order)

    def _repair(self, item: dict, node: Node, by_key: dict, *, multi_source: bool) -> None:
        span = node.first_span()
        source_id = span.get("source_id", "s1")
        section = by_key[(source_id, span["section_id"])]
        chunk = chunk_text(section["text"])[span["chunk"]]
        section_payload = {
            "section_id": section["section_id"],
            "label": section["label"],
            "chunk": span["chunk"],
            "text": chunk,
        }
        if multi_source:
            section_payload["source_id"] = source_id
            section_payload["source_title"] = section.get("source_title", "")
        payload = {
            "mode": "repair",
            "item_id": item["item_id"],
            "title": item["title"],
            "section": section_payload,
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

    def persist_dag(
        self,
        item: dict,
        nodes: list[Node],
        edges: list[Edge],
        *,
        strategy_fn: Callable[[dict], object],
    ) -> None:
        item_id = item["item_id"]
        first = item["diagnostic_queue"] is None
        self.store.replace_dag(item_id, nodes, edges)
        for node in nodes:
            self.store.ensure_card_row(node.concept_key, node.title, node.principle, item_id)
        if first:
            strategy = strategy_fn(item)
            counts = graph.descendant_counts(
                [
                    Node(n["concept_key"], n["title"], n["principle"], n["source_spans"])
                    for n in self.store.nodes(item_id)
                ],
                [Edge(e["src"], e["dst"]) for e in self.store.edges(item_id)],
            )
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
