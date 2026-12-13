"""Deterministic scope answers. The description path is the only model call."""

from __future__ import annotations

import re

NUMBER_RE = re.compile(r"^\d+(?:\.\d+)*$")
QUALIFIED_RE = re.compile(r"^(s\d+)(?::(whole|all|\d+(?:\.\d+)*))?$", re.IGNORECASE)
YES = {"yes", "y", "map these", "confirm", "ok"}
WHOLE_WORDS = {"whole", "whole document", "whole topic", "all"}


def is_yes(answer: str) -> bool:
    return answer.strip().lower() in YES


def is_whole(answer: str) -> bool:
    return answer.strip().lower() in WHOLE_WORDS


def expand(section_ids: list[str], chosen: list[str]) -> list[str]:
    selected: list[str] = []
    for section_id in section_ids:
        if any(section_id == pick or section_id.startswith(pick + ".") for pick in chosen):
            selected.append(section_id)
    return selected


def classify(answer: str, sections: list[dict]) -> tuple[str, list[str]]:
    """Return (kind, ids). kind is empty, whole, numbers, names, ambiguous, or description."""
    text = answer.strip()
    lowered = text.lower()
    if not lowered:
        return "empty", []
    if lowered in WHOLE_WORDS:
        return "whole", [section["section_id"] for section in sections]

    tokens = [token for token in re.split(r"[\s,]+", text) if token]
    if tokens and all(NUMBER_RE.fullmatch(token) for token in tokens):
        known = {section["section_id"] for section in sections}
        chosen = [token for token in tokens if token in known or any(sid.startswith(token + ".") for sid in known)]
        return "numbers", expand([section["section_id"] for section in sections], chosen)

    hits = [
        section["section_id"]
        for section in sections
        if text.lower() in section["label"].lower()
    ]
    if len(hits) == 1:
        return "names", expand([section["section_id"] for section in sections], hits)
    if len(hits) > 1:
        return "ambiguous", expand([section["section_id"] for section in sections], hits)
    return "description", []


def classify_multi(
    answer: str,
    sources_with_sections: list[tuple[dict, list[dict]]],
) -> tuple[str, dict[str, list[str]]]:
    """Deterministic multi-source scope classification.

    Returns (kind, selections) where selections maps source_id -> expanded section_ids.
    When len(sources_with_sections) == 1, delegates directly to single-source classify().
    """
    if len(sources_with_sections) == 1:
        src, sections = sources_with_sections[0]
        kind, ids = classify(answer, sections)
        return kind, ({src["source_id"]: ids} if ids else {})

    text = answer.strip()
    lowered = text.lower()
    if not lowered:
        return "empty", {}
    if lowered in WHOLE_WORDS:
        return "whole", {
            src["source_id"]: [s["section_id"] for s in sections]
            for src, sections in sources_with_sections
        }

    by_source = {src["source_id"].lower(): (src, sections) for src, sections in sources_with_sections}
    tokens = [token for token in re.split(r"[\s,]+", text) if token]

    # Qualified source tokens: e.g. "s1", "s1:3", "s1:3.2", "s2:whole"
    if tokens and all(QUALIFIED_RE.fullmatch(token) for token in tokens):
        grouped: dict[str, list[str]] = {}
        for token in tokens:
            match = QUALIFIED_RE.fullmatch(token)
            assert match is not None
            sid_key = match.group(1).lower()
            spec = match.group(2)
            if sid_key not in by_source:
                continue
            src, sections = by_source[sid_key]
            all_ids = [s["section_id"] for s in sections]
            if spec is None or spec.lower() in {"whole", "all"}:
                picks = all_ids
            else:
                known = set(all_ids)
                chosen = [spec] if (spec in known or any(x.startswith(spec + ".") for x in known)) else []
                picks = expand(all_ids, chosen)
            if picks:
                existing = grouped.setdefault(src["source_id"], [])
                for pid in picks:
                    if pid not in existing:
                        existing.append(pid)
        return "numbers", grouped

    # Source title substring match (e.g., "FlashAttention")
    title_hits = [
        (src, sections)
        for src, sections in sources_with_sections
        if lowered in src["title"].lower()
    ]
    if title_hits:
        selections = {
            src["source_id"]: [s["section_id"] for s in sections]
            for src, sections in title_hits
        }
        return ("names" if len(title_hits) == 1 else "ambiguous"), selections

    # Section label substring match across sources
    label_hits: dict[str, list[str]] = {}
    hit_count = 0
    for src, sections in sources_with_sections:
        hits = [s["section_id"] for s in sections if lowered in s["label"].lower()]
        if hits:
            hit_count += len(hits)
            label_hits[src["source_id"]] = expand([s["section_id"] for s in sections], hits)
    if hit_count == 1:
        return "names", label_hits
    if hit_count > 1:
        return "ambiguous", label_hits

    return "description", {}
