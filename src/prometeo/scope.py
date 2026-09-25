"""Deterministic scope answers. The description path is the only model call."""

from __future__ import annotations

import re

NUMBER_RE = re.compile(r"^\d+(?:\.\d+)*$")
YES = {"yes", "y", "map these", "confirm", "ok"}


def is_yes(answer: str) -> bool:
    return answer.strip().lower() in YES


def expand(section_ids: list[str], chosen: list[str]) -> list[str]:
    selected: list[str] = []
    for section_id in section_ids:
        if any(section_id == pick or section_id.startswith(pick + ".") for pick in chosen):
            selected.append(section_id)
    return selected


def classify(answer: str, sections: list[dict]) -> tuple[str, list[str]]:
    """Return (kind, ids). kind is whole, numbers, names, ambiguous, or description."""
    text = answer.strip()
    lowered = text.lower()
    if not lowered:
        return "empty", []
    if lowered in {"whole", "whole document"}:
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
