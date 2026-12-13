"""Deterministic quiz planning, choice shuffling, answer parsing, and FSRS rating mapping."""

from __future__ import annotations

import random
import re

from prometeo.textutil import normalize_match

MCQ_LABELS = ("A", "B", "C", "D")
MCQ_NUMBER_TO_LABEL = {"1": "A", "2": "B", "3": "C", "4": "D"}
TRUE_TOKENS = {"true", "t", "yes", "y", "vero", "v", "1"}
FALSE_TOKENS = {"false", "f", "no", "n", "falso", "0"}

_MCQ_PHRASE_RE = re.compile(
    r"^(?:(?:option|choice|answer|letter)\s*(?:is|:)?\s*|(?:i\s+think|it\s*'?s|it\s+is|go\s+with)\s+(?:option\s+|choice\s+)?)?\(?([a-dA-D]|[1-4])\)?[.!?:)]*$",
    re.IGNORECASE,
)
_TF_PHRASE_RE = re.compile(
    r"^(?:(?:answer|it\s*'?s|it\s+is|that\s*'?s|that\s+is|i\s+think(?:\s+it\s*'?s|\s+it\s+is)?)\s*(?:is|:)?\s*)?(true|false|t|f|yes|no|y|n|vero|falso|v|1|0)[.!?:)]*$",
    re.IGNORECASE,
)


def plan_quiz(
    due_reviews: list[str],
    last_types: dict[str, str | None],
    *,
    min_questions: int = 4,
    max_questions: int = 5,
    max_per_concept: int = 3,
) -> list[dict]:
    """Build deterministic quiz slots from ordered due concepts.

    Each slot is ``{"slot": int, "concept_key": str, "question_type": "mcq" | "true_false"}``.
    """
    if not due_reviews or max_questions <= 0 or max_per_concept <= 0:
        return []

    selected = list(due_reviews[:max_questions])
    counts: dict[str, int] = {key: 1 for key in selected}
    target = min(max(min_questions, len(selected)), max_questions, len(selected) * max_per_concept)
    total = len(selected)
    while total < target:
        progressed = False
        for key in selected:
            if total >= target:
                break
            if counts[key] < max_per_concept:
                counts[key] += 1
                total += 1
                progressed = True
        if not progressed:
            break

    # Assign question types per concept, balancing MCQ (~60%) and True/False (~40%)
    # and rotating away from the last question type used for that concept.
    per_concept_types: dict[str, list[str]] = {}
    single_tf_budget = max(1, len(selected) // 3) if len(selected) >= 2 else 0
    single_tf_used = 0

    for idx, key in enumerate(selected):
        n = counts[key]
        last = last_types.get(key)
        if n == 1:
            if last == "mcq" and single_tf_used < single_tf_budget:
                qtype = "true_false"
                single_tf_used += 1
            elif last == "true_false":
                qtype = "mcq"
            elif idx % 3 == 1 and single_tf_used < single_tf_budget:
                qtype = "true_false"
                single_tf_used += 1
            else:
                qtype = "mcq"
            per_concept_types[key] = [qtype]
        else:
            start = "true_false" if last == "mcq" else "mcq"
            other = "mcq" if start == "true_false" else "true_false"
            types = [start if i % 2 == 0 else other for i in range(n)]
            per_concept_types[key] = types

    # Interleave slots across concepts so consecutive questions vary topic when possible.
    slots: list[dict] = []
    max_depth = max(counts.values())
    for depth in range(max_depth):
        for key in selected:
            qtypes = per_concept_types[key]
            if depth < len(qtypes):
                slots.append(
                    {
                        "slot": len(slots),
                        "concept_key": key,
                        "question_type": qtypes[depth],
                    }
                )
    return slots


def finalize_questions(
    raw_questions: list[dict],
    slots: list[dict],
    concept_titles: dict[str, str],
    *,
    rng: random.Random | None = None,
) -> list[dict]:
    """Shuffle MCQ choices in Python to remove LLM position bias and normalize answers."""
    chooser = rng or random.SystemRandom()
    by_slot = {q["slot"]: q for q in raw_questions}
    finalized: list[dict] = []

    for slot in slots:
        q = by_slot[slot["slot"]]
        key = slot["concept_key"]
        qtype = slot["question_type"]
        if qtype == "mcq":
            indexed = list(enumerate(q["choices"]))
            chooser.shuffle(indexed)
            choices = [text for _, text in indexed]
            correct_pos = next(pos for pos, (orig_idx, _) in enumerate(indexed) if orig_idx == q["correct_index"])
            finalized.append(
                {
                    "index": len(finalized),
                    "concept_key": key,
                    "concept_title": concept_titles.get(key, key),
                    "question_type": "mcq",
                    "prompt": q["prompt"],
                    "choices": choices,
                    "correct": MCQ_LABELS[correct_pos],
                    "explanation": q["explanation"],
                }
            )
        else:
            finalized.append(
                {
                    "index": len(finalized),
                    "concept_key": key,
                    "concept_title": concept_titles.get(key, key),
                    "question_type": "true_false",
                    "prompt": q["prompt"],
                    "choices": None,
                    "correct": "true" if q["answer"] else "false",
                    "explanation": q["explanation"],
                }
            )
    return finalized


def parse_answer(text: str, question: dict) -> str | None:
    """Parse a learner reply into ``A``..``D`` for MCQ or ``true``/``false`` for True/False."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    qtype = question["question_type"]
    if qtype == "mcq":
        match = _MCQ_PHRASE_RE.match(cleaned)
        if match:
            token = match.group(1).upper()
            return MCQ_NUMBER_TO_LABEL.get(token, token)
        norm = normalize_match(cleaned)
        if norm:
            choices = question.get("choices") or []
            exact = [MCQ_LABELS[i] for i, choice in enumerate(choices) if normalize_match(choice) == norm]
            if len(exact) == 1:
                return exact[0]
        return None

    match = _TF_PHRASE_RE.match(cleaned)
    if match:
        token = match.group(1).lower()
        if token in TRUE_TOKENS:
            return "true"
        if token in FALSE_TOKENS:
            return "false"
    return None


def display_answer(value: str, question_type: str) -> str:
    if question_type == "true_false":
        return "True" if value == "true" else "False"
    return value.upper()


def rate_concept(correct_count: int, total_count: int) -> tuple[str, str | None]:
    """Map quiz accuracy for a single concept to an FSRS rating and optional failure reason."""
    if total_count <= 0:
        return "again", "missed_quiz"
    if correct_count == total_count:
        return "good", None
    if correct_count > 0 and correct_count * 2 >= total_count:
        return "hard", "partial"
    return "again", "missed_quiz"
