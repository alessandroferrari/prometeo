"""Skill calls: validate, retry once, then fail without a state change."""

from __future__ import annotations

from typing import Callable

from prometeo.textutil import ANGLE_LABELS, FORK_LINE

LLM = Callable[[str, dict, float], dict]


class SkillFailure(Exception):
    pass


def call_skill(llm: LLM, skill: str, payload: dict, validate, temperature: float):
    error = None
    for _attempt in range(2):
        request = dict(payload)
        if error is not None:
            request["validation_error"] = error
        try:
            raw = llm(skill, request, temperature)
            return validate(raw)
        except SkillFailure:
            raise
        except Exception as exc:  # noqa: BLE001 — one retry, then a clean failure
            error = str(exc)
    raise SkillFailure(error or "invalid skill output")


def validate_cartographer(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("cartographer output must be an object")
    nodes = raw.get("nodes")
    edges = raw.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError("nodes and edges must be lists")
    for node in nodes:
        if not isinstance(node, dict) or "concept_key" not in node:
            raise ValueError("each node needs concept_key")
    for edge in edges:
        if not isinstance(edge, dict) or "src" not in edge or "dst" not in edge:
            raise ValueError("each edge needs src and dst")
    return {"nodes": nodes, "edges": edges}


def validate_open_coach(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("bite output must be an object")
    if "probe" in raw:
        raise ValueError("open and coach must not include a probe")
    messages = raw.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, str) and m.strip() for m in messages):
        raise ValueError("messages must be a non-empty list of strings")
    if any(FORK_LINE in message for message in messages):
        raise ValueError("the model must not write the fork line")
    if any("/prometeo_" in message for message in messages):
        raise ValueError("the model must not name a command")
    return {"messages": messages}


def validate_probe(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("probe output must be an object")
    messages = raw.get("messages")
    probe = raw.get("probe")
    if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], str):
        raise ValueError("probe messages must be one bridge sentence")
    if not isinstance(probe, dict):
        raise ValueError("probe is required")
    probe_type = probe.get("probe_type")
    prompt = str(probe.get("prompt") or "").strip()
    points = probe.get("expected_points")
    if probe_type not in {"explain", "contrast", "apply"}:
        raise ValueError("probe_type must be explain, contrast, or apply")
    if not prompt:
        raise ValueError("probe prompt is empty")
    if not isinstance(points, list) or not 2 <= len(points) <= 4:
        raise ValueError("expected_points must have 2 to 4 entries")
    criteria = []
    cleaned = []
    for point in points:
        if not isinstance(point, dict):
            raise ValueError("expected point must be an object")
        criterion = point.get("criterion")
        text = str(point.get("point") or "").strip()
        if criterion not in {"claim", "reason", "implication"} or not text:
            raise ValueError("expected point needs criterion and point")
        criteria.append(criterion)
        cleaned.append({"criterion": criterion, "point": text})
    if "claim" not in criteria or "reason" not in criteria:
        raise ValueError("expected_points need a claim and a reason")
    return {
        "messages": messages,
        "probe": {"probe_type": probe_type, "prompt": prompt, "expected_points": cleaned},
    }


def validate_judge(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("judge output must be an object")
    rubric = raw.get("rubric")
    if not isinstance(rubric, dict):
        raise ValueError("rubric is required")
    for name in ("claim", "reason", "implication"):
        entry = rubric.get(name)
        if not isinstance(entry, dict) or entry.get("verdict") not in {"yes", "partial", "no", "n/a"}:
            raise ValueError(f"rubric.{name} needs a verdict")
    if not isinstance(raw.get("parroting"), bool) or not isinstance(raw.get("off_topic"), bool):
        raise ValueError("parroting and off_topic must be booleans")
    transfer = raw.get("transfer_quote")
    if transfer is not None and not isinstance(transfer, str):
        raise ValueError("transfer_quote must be a string or null")
    observed = raw.get("observed")
    if not isinstance(observed, str) or not observed.strip():
        raise ValueError("observed is required")
    return {
        "rubric": rubric,
        "transfer_quote": transfer,
        "parroting": raw["parroting"],
        "off_topic": raw["off_topic"],
        "observed": observed.strip(),
    }


def validate_scope(raw: dict) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("section_ids"), list):
        raise ValueError("scope resolver must return section_ids")
    return {"section_ids": [str(item) for item in raw["section_ids"]]}


def probe_rotates(probe_type: str, last_probe_type: str | None) -> None:
    if last_probe_type and probe_type == last_probe_type:
        raise ValueError("probe_type must differ from last_probe_type")


def angle_labels_present(labels: set[str]) -> bool:
    return len(labels & ANGLE_LABELS) >= 2
