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
    image = _validate_image(raw.get("image"))
    out: dict = {"messages": messages}
    if image is not None:
        out["image"] = image
    return out


def _validate_image(raw_image) -> dict | None:
    if raw_image is None:
        return None
    if not isinstance(raw_image, dict):
        raise ValueError("image must be an object or null")
    needed = raw_image.get("needed")
    if not isinstance(needed, bool):
        raise ValueError("image.needed must be a boolean")
    if not needed:
        return {"needed": False}
    prompt = str(raw_image.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("image.prompt must be non-empty when image.needed is true")
    if "/prometeo_" in prompt:
        raise ValueError("image.prompt must not name a command")
    caption = str(raw_image.get("caption") or "").strip()
    if "/prometeo_" in caption:
        raise ValueError("image.caption must not name a command")
    return {"needed": True, "prompt": prompt, "caption": caption[:900]}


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


def validate_cartographer_link(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("cartographer link output must be an object")
    edges = raw.get("edges")
    if not isinstance(edges, list):
        raise ValueError("edges must be a list")
    for edge in edges:
        if not isinstance(edge, dict) or "src" not in edge or "dst" not in edge:
            raise ValueError("each edge needs src and dst")
    return {"edges": edges}


def validate_scope(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("scope resolver must return an object")
    if isinstance(raw.get("selections"), list):
        cleaned = []
        for entry in raw["selections"]:
            if not isinstance(entry, dict) or "source_id" not in entry or not isinstance(entry.get("section_ids"), list):
                raise ValueError("each selection needs source_id and section_ids")
            cleaned.append(
                {
                    "source_id": str(entry["source_id"]),
                    "section_ids": [str(item) for item in entry["section_ids"]],
                }
            )
        return {"selections": cleaned}
    if isinstance(raw.get("section_ids"), list):
        return {"section_ids": [str(item) for item in raw["section_ids"]]}
    raise ValueError("scope resolver must return section_ids or selections")


def validate_quiz(raw: dict, slots: list[dict]) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("quiz output must be an object")
    questions = raw.get("questions")
    if not isinstance(questions, list) or len(questions) != len(slots):
        raise ValueError(f"quiz must return exactly {len(slots)} questions")
    expected = {slot["slot"]: slot for slot in slots}
    seen: set[int] = set()
    cleaned: list[dict] = []
    for item in questions:
        if not isinstance(item, dict):
            raise ValueError("each question must be an object")
        slot_id = item.get("slot")
        if isinstance(slot_id, bool) or not isinstance(slot_id, int) or slot_id not in expected:
            raise ValueError(f"unknown slot {slot_id!r}")
        if slot_id in seen:
            raise ValueError(f"duplicate slot {slot_id}")
        seen.add(slot_id)
        spec = expected[slot_id]
        if item.get("concept_key") != spec["concept_key"]:
            raise ValueError(f"slot {slot_id} concept_key must be {spec['concept_key']}")
        qtype = item.get("question_type")
        if qtype != spec["question_type"]:
            raise ValueError(f"slot {slot_id} question_type must be {spec['question_type']}")
        prompt = str(item.get("prompt") or "").strip()
        explanation = str(item.get("explanation") or "").strip()
        if not prompt:
            raise ValueError(f"slot {slot_id} prompt is empty")
        if not explanation:
            raise ValueError(f"slot {slot_id} explanation is empty")
        if "/prometeo_" in prompt or "/prometeo_" in explanation:
            raise ValueError("quiz must not name a command")
        if qtype == "mcq":
            choices = item.get("choices")
            if not isinstance(choices, list) or len(choices) != 4:
                raise ValueError(f"slot {slot_id} mcq needs exactly 4 choices")
            trimmed = [str(c).strip() for c in choices if isinstance(c, str) and c.strip()]
            if len(trimmed) != 4 or len({c.lower() for c in trimmed}) != 4:
                raise ValueError(f"slot {slot_id} mcq choices must be 4 distinct non-empty strings")
            if any("/prometeo_" in c for c in trimmed):
                raise ValueError("quiz choices must not name a command")
            correct_index = item.get("correct_index")
            if isinstance(correct_index, bool) or not isinstance(correct_index, int) or not 0 <= correct_index <= 3:
                raise ValueError(f"slot {slot_id} correct_index must be 0..3")
            cleaned.append(
                {
                    "slot": slot_id,
                    "concept_key": spec["concept_key"],
                    "question_type": "mcq",
                    "prompt": prompt,
                    "choices": trimmed,
                    "correct_index": correct_index,
                    "explanation": explanation,
                }
            )
        else:
            answer = item.get("answer")
            if not isinstance(answer, bool):
                raise ValueError(f"slot {slot_id} true_false answer must be a boolean")
            cleaned.append(
                {
                    "slot": slot_id,
                    "concept_key": spec["concept_key"],
                    "question_type": "true_false",
                    "prompt": prompt,
                    "answer": answer,
                    "explanation": explanation,
                }
            )
    cleaned.sort(key=lambda entry: entry["slot"])
    return {"questions": cleaned}


def probe_rotates(probe_type: str, last_probe_type: str | None) -> None:
    if last_probe_type and probe_type == last_probe_type:
        raise ValueError("probe_type must differ from last_probe_type")


CHECK_VERDICTS = {"solid", "mostly_correct", "partial", "needs_review"}


def _clean_feedback_list(raw_list, field: str) -> list[str]:
    if not isinstance(raw_list, list):
        raise ValueError(f"{field} must be a list of strings")
    cleaned: list[str] = []
    for entry in raw_list:
        if not isinstance(entry, str):
            raise ValueError(f"{field} entries must be strings")
        text = entry.strip()
        if not text:
            continue
        if "/prometeo_" in text:
            raise ValueError(f"{field} must not name a command")
        cleaned.append(text)
    return cleaned


def validate_check_understanding(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("check_understanding output must be an object")
    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in CHECK_VERDICTS:
        raise ValueError("verdict must be one of solid, mostly_correct, partial, needs_review")
    what_is_right = _clean_feedback_list(raw.get("what_is_right"), "what_is_right")
    concept_feedback = _clean_feedback_list(raw.get("concept_feedback"), "concept_feedback")
    terminology_feedback = _clean_feedback_list(raw.get("terminology_feedback"), "terminology_feedback")
    important_omissions = _clean_feedback_list(raw.get("important_omissions"), "important_omissions")
    summary = str(raw.get("summary") or "").strip()
    if not summary:
        raise ValueError("summary must be a non-empty string")
    if "/prometeo_" in summary:
        raise ValueError("summary must not name a command")
    return {
        "verdict": verdict,
        "what_is_right": what_is_right,
        "concept_feedback": concept_feedback,
        "terminology_feedback": terminology_feedback,
        "important_omissions": important_omissions,
        "summary": summary,
    }


def angle_labels_present(labels: set[str]) -> bool:
    return len(labels & ANGLE_LABELS) >= 2
