"""Cartographer merge, cycle repair, and teaching-material gaps."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import networkx as nx

from prometeo.textutil import ANGLE_LABELS, concept_key, principle_is_trivial

log = logging.getLogger("prometeo.merge")


@dataclass
class Node:
    concept_key: str
    title: str
    principle: str
    source_spans: list[dict] = field(default_factory=list)
    supporting_context: list[str] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)
    visualizations: list[dict] = field(default_factory=list)
    angles: list[dict] = field(default_factory=list)
    material_gaps: list[str] = field(default_factory=list)

    def first_span(self) -> dict | None:
        return self.source_spans[0] if self.source_spans else None


@dataclass
class Edge:
    src: str
    dst: str
    relation: str = "depends_on"
    origin: str = "chunk"


@dataclass
class ChunkOutput:
    section_id: str
    label: str
    chunk: int
    nodes: list[dict]
    edges: list[dict]
    known_keys: list[str]
    matrix_keys: list[str]
    source_id: str = "s1"
    source_title: str = ""


def _clean_example(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    setup = str(raw.get("setup") or "").strip()
    walkthrough = str(raw.get("walkthrough") or "").strip()
    if not (title and setup and walkthrough):
        return None
    return {"title": title, "setup": setup, "walkthrough": walkthrough}


def _clean_viz(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    caption = str(raw.get("caption") or "").strip()
    kind = str(raw.get("kind") or "").strip()
    body = str(raw.get("body") or "").strip()
    if kind not in {"ascii", "prose"} or not caption or not body:
        return None
    return {"caption": caption, "kind": kind, "body": body}


def _clean_angle(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") or "").strip()
    body = str(raw.get("body") or "").strip()
    if label not in ANGLE_LABELS or not body:
        return None
    return {"label": label, "body": body}


def clean_node_fields(raw: dict) -> dict | None:
    key = concept_key(str(raw.get("concept_key") or ""))
    title = str(raw.get("title") or "").strip()
    principle = str(raw.get("principle") or "").strip()
    if not key or not title or principle_is_trivial(principle, title):
        return None
    context = [str(item).strip() for item in raw.get("supporting_context") or [] if str(item).strip()]
    examples = [item for item in (_clean_example(e) for e in raw.get("examples") or []) if item]
    visualizations = [item for item in (_clean_viz(v) for v in raw.get("visualizations") or []) if item]
    angles = [item for item in (_clean_angle(a) for a in raw.get("angles") or []) if item]
    return {
        "concept_key": key,
        "title": title,
        "principle": principle,
        "supporting_context": context,
        "examples": examples,
        "visualizations": visualizations,
        "angles": angles,
    }


def material_gaps(node: Node) -> list[str]:
    gaps: list[str] = []
    if not node.examples:
        gaps.append("example")
    if not node.visualizations:
        gaps.append("visualization")
    if len({angle["label"] for angle in node.angles}) < 2:
        gaps.append("angle")
    return gaps


def _longer(a: str, b: str) -> str:
    return a if len(a) >= len(b) else b


def _span_key(span: dict) -> tuple[str, str, int]:
    return (span.get("source_id", "s1"), span["section_id"], span["chunk"])


def _union_node(existing: Node, incoming: dict, span: dict) -> None:
    if len(incoming["principle"]) > len(existing.principle):
        existing.principle = incoming["principle"]
    if not any(_span_key(s) == _span_key(span) for s in existing.source_spans):
        existing.source_spans.append(span)
    for item in incoming["supporting_context"]:
        if item not in existing.supporting_context:
            existing.supporting_context.append(item)
    titles = {ex["title"] for ex in existing.examples}
    for ex in incoming["examples"]:
        if ex["title"] not in titles:
            existing.examples.append(ex)
            titles.add(ex["title"])
    captions = {viz["caption"] for viz in existing.visualizations}
    for viz in incoming["visualizations"]:
        if viz["caption"] not in captions:
            existing.visualizations.append(viz)
            captions.add(viz["caption"])
    by_label = {angle["label"]: angle for angle in existing.angles}
    for angle in incoming["angles"]:
        current = by_label.get(angle["label"])
        if current is None:
            existing.angles.append(angle)
            by_label[angle["label"]] = angle
        elif len(angle["body"]) > len(current["body"]):
            current["body"] = angle["body"]
    existing.examples = _cap(existing.examples, "walkthrough")
    existing.visualizations = _cap(existing.visualizations, "body")


def _cap(items: list[dict], field_name: str) -> list[dict]:
    if len(items) <= 3:
        return items
    ranked = sorted(enumerate(items), key=lambda pair: (len(pair[1][field_name]), -pair[0]))
    drop = {ranked[i][0] for i in range(len(items) - 3)}
    return [item for index, item in enumerate(items) if index not in drop]


def _order_for_span(span: dict, section_order: dict) -> tuple[int, int, int]:
    """Return (source_order, section_order, chunk) for either legacy or multi-source maps."""
    source_id = span.get("source_id", "s1")
    section_id = span["section_id"]
    chunk = span.get("chunk", 0)
    pair = (source_id, section_id)
    if pair in section_order:
        value = section_order[pair]
        if isinstance(value, tuple):
            return (value[0], value[1], chunk)
        return (0, int(value), chunk)
    if section_id in section_order:
        value = section_order[section_id]
        if isinstance(value, tuple):
            return (value[0], value[1], chunk)
        return (0, int(value), chunk)
    return (10**9, 10**9, chunk)


def merge_calls(calls: list[ChunkOutput], section_order: dict) -> tuple[list[Node], list[Edge], list[tuple[str, str]]]:
    nodes: dict[str, Node] = {}
    edges: dict[tuple[str, str], Edge] = {}
    for call in calls:
        emitted: set[str] = set()
        cleaned: list[dict] = []
        for raw in call.nodes:
            item = clean_node_fields(raw)
            if item is None:
                continue
            emitted.add(item["concept_key"])
            cleaned.append(item)
        span = {
            "source_id": call.source_id,
            "source_title": call.source_title,
            "section_id": call.section_id,
            "label": call.label,
            "chunk": call.chunk,
        }
        for item in cleaned:
            existing = nodes.get(item["concept_key"])
            if existing is None:
                nodes[item["concept_key"]] = Node(
                    concept_key=item["concept_key"],
                    title=item["title"],
                    principle=item["principle"],
                    source_spans=[span],
                    supporting_context=list(item["supporting_context"]),
                    examples=list(item["examples"]),
                    visualizations=list(item["visualizations"]),
                    angles=list(item["angles"]),
                )
            else:
                _union_node(existing, item, span)
        matrix = set(call.matrix_keys)
        known = set(call.known_keys)
        for raw_edge in call.edges:
            src = concept_key(str(raw_edge.get("src") or ""))
            dst = concept_key(str(raw_edge.get("dst") or ""))
            if not src or not dst or raw_edge.get("relation", "depends_on") != "depends_on":
                continue
            for endpoint in (src, dst):
                if endpoint in matrix and endpoint not in emitted and endpoint not in known:
                    src = None
                    break
            if src is None or dst is None:
                continue
            edges[(src, dst)] = Edge(src, dst, origin="chunk")

    for node in nodes.values():
        node.source_spans.sort(key=lambda span: _order_for_span(span, section_order))

    present = set(nodes)
    edges = {key: edge for key, edge in edges.items() if edge.src in present and edge.dst in present and edge.src != edge.dst}

    drops = _break_cycles(nodes, edges, section_order)
    for node in nodes.values():
        node.material_gaps = material_gaps(node)
    ordered = sorted(nodes.values(), key=lambda node: (_span_order(node, section_order), node.concept_key))
    return ordered, list(edges.values()), drops


def merge_link_edges(
    nodes: list[Node],
    edges: list[Edge],
    raw_link_edges: list[dict],
    section_order: dict,
) -> tuple[list[Edge], list[tuple[str, str]]]:
    """Merge cross-source link-pass edges into an existing DAG, breaking any cycles."""
    by_key = {node.concept_key: node for node in nodes}
    edge_map: dict[tuple[str, str], Edge] = {(edge.src, edge.dst): edge for edge in edges}
    for raw_edge in raw_link_edges:
        src = concept_key(str(raw_edge.get("src") or ""))
        dst = concept_key(str(raw_edge.get("dst") or ""))
        if not src or not dst or src == dst:
            continue
        if raw_edge.get("relation", "depends_on") != "depends_on":
            continue
        if src not in by_key or dst not in by_key:
            continue
        if (src, dst) not in edge_map:
            edge_map[(src, dst)] = Edge(src, dst, origin="link")
    drops = _break_cycles(by_key, edge_map, section_order)
    return list(edge_map.values()), drops


def prune_source_from_dag(
    nodes: list[Node],
    edges: list[Edge],
    removed_source_id: str,
    section_order: dict,
) -> tuple[list[Node], list[Edge], list[str]]:
    """Drop spans belonging to removed_source_id; drop nodes with no surviving spans."""
    kept: list[Node] = []
    dropped: list[str] = []
    for node in nodes:
        remaining = [span for span in node.source_spans if span.get("source_id", "s1") != removed_source_id]
        if not remaining:
            dropped.append(node.concept_key)
            continue
        remaining.sort(key=lambda span: _order_for_span(span, section_order))
        node.source_spans = remaining
        kept.append(node)
    present = {node.concept_key for node in kept}
    kept_edges = [edge for edge in edges if edge.src in present and edge.dst in present and edge.src != edge.dst]
    kept.sort(key=lambda node: (_span_order(node, section_order), node.concept_key))
    return kept, kept_edges, dropped


def apply_repair(node: Node, repair_nodes: list[dict]) -> None:
    """Merge a repair call into this node only. Other keys and edges are ignored."""
    for raw in repair_nodes:
        cleaned = clean_node_fields(raw)
        if cleaned is None or cleaned["concept_key"] != node.concept_key:
            continue
        _union_node(
            node,
            cleaned,
            node.source_spans[0]
            if node.source_spans
            else {"source_id": "s1", "source_title": "", "section_id": "", "label": "", "chunk": 0},
        )
        break
    node.material_gaps = material_gaps(node)


def _span_order(node: Node, section_order: dict) -> tuple[int, int, int]:
    span = node.first_span()
    if span is None:
        return (10**9, 10**9, 0)
    return _order_for_span(span, section_order)


def _break_cycles(nodes: dict[str, Node], edges: dict[tuple[str, str], Edge], section_order: dict) -> list[tuple[str, str]]:
    drops: list[tuple[str, str]] = []
    while True:
        graph = nx.DiGraph()
        graph.add_nodes_from(nodes)
        graph.add_edges_from(edges)
        try:
            cycle = nx.find_cycle(graph)
        except nx.NetworkXNoCycle:
            break

        def rank(edge_pair: tuple) -> tuple[int, int, int, str]:
            src, dst = edge_pair[0], edge_pair[1]
            edge = edges.get((src, dst))
            is_link = 1 if (edge is not None and edge.origin == "link") else 0
            node = nodes[dst]
            order = _span_order(node, section_order)
            return (is_link, order[0], order[1], dst)

        chosen = max(cycle, key=rank)
        src, dst = chosen[0], chosen[1]
        edges.pop((src, dst), None)
        drops.append((src, dst))
        log.info("dropped cycle edge %s -> %s", src, dst)
    return drops


def descendant_counts(nodes: list[Node], edges: list[Edge]) -> dict[str, int]:
    graph = nx.DiGraph()
    graph.add_nodes_from(node.concept_key for node in nodes)
    graph.add_edges_from((edge.src, edge.dst) for edge in edges)
    return {node: len(nx.descendants(graph, node)) for node in graph.nodes}


def topological_keys(nodes: list[Node], edges: list[Edge], section_order: dict) -> list[str]:
    by_key = {node.concept_key: node for node in nodes}
    graph = nx.DiGraph()
    graph.add_nodes_from(by_key)
    graph.add_edges_from((edge.src, edge.dst) for edge in edges if edge.src in by_key and edge.dst in by_key)

    def sort_key(key: str) -> tuple[int, int, int, str]:
        return (*_span_order(by_key[key], section_order), key)

    return list(nx.lexicographical_topological_sort(graph, key=sort_key))
