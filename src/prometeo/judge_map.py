"""Skill 6 runner mapping: quotes, rubric, rating. No model call."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz

from prometeo.textutil import normalize_match

log = logging.getLogger("prometeo.judge")

RATING_ORDER = ["again", "hard", "good", "easy"]
CRITERIA = ("claim", "reason", "implication")


@dataclass
class MappedJudge:
    rating: str
    failure_reason: str | None
    downgrades: list[str]
    rubric: dict
    transfer_quote: str | None
    parroting: bool
    off_topic: bool
    observed: str


def _quote_passes(quote: str | None, reply: str, threshold: float) -> bool:
    if not quote:
        return False
    left = normalize_match(quote)
    right = normalize_match(reply)
    if not left:
        return False
    if left in right:
        return True
    return fuzz.partial_ratio(left, right) >= threshold


def map_rubric(
    *,
    rubric: dict,
    expected_points: list[dict],
    reply: str,
    transfer_quote: str | None,
    parroting: bool,
    off_topic: bool,
    observed: str,
    kind: str,
    quote_match_threshold: float,
) -> MappedJudge:
    expected = {name: [] for name in CRITERIA}
    for point in expected_points:
        criterion = point.get("criterion")
        if criterion in expected:
            expected[criterion].append(point)

    downgrades: list[str] = []
    cleaned: dict[str, dict] = {}
    for name in CRITERIA:
        entry = dict(rubric.get(name) or {})
        verdict = entry.get("verdict")
        quote = entry.get("quote")
        if verdict not in {"yes", "partial", "no", "n/a"}:
            verdict = "no"
        if not expected[name]:
            if verdict != "n/a":
                downgrades.append(f"{name}: forced n/a")
                log.info("downgrade %s forced n/a", name)
            cleaned[name] = {"verdict": "n/a", "quote": None}
            continue
        if verdict == "n/a":
            downgrades.append(f"{name}: n/a with expected points -> no")
            log.info("downgrade %s n/a became no", name)
            verdict = "no"
            quote = None
        if verdict in {"yes", "partial"}:
            if not _quote_passes(quote, reply, quote_match_threshold):
                downgrades.append(f"{name}: quote failed -> no")
                log.info("downgrade %s quote failed", name)
                verdict = "no"
                quote = None
        else:
            quote = None
        cleaned[name] = {"verdict": verdict, "quote": quote}

    transfer = transfer_quote
    if transfer is not None and not _quote_passes(transfer, reply, quote_match_threshold):
        downgrades.append("transfer_quote failed")
        log.info("downgrade transfer_quote")
        transfer = None

    if off_topic and any(cleaned[name]["verdict"] in {"yes", "partial"} for name in CRITERIA):
        downgrades.append("off_topic cleared")
        log.info("downgrade off_topic cleared")
        off_topic = False

    graded = [cleaned[name]["verdict"] for name in CRITERIA if cleaned[name]["verdict"] != "n/a"]
    claim = cleaned["claim"]["verdict"]

    if off_topic:
        rating, reason = "again", "off_topic"
    elif claim == "no" and parroting:
        rating, reason = "again", "parroting"
    elif claim == "no":
        rating, reason = "again", "missing_idea"
    elif parroting:
        rating, reason = "hard", "parroting"
    elif any(verdict in {"partial", "no"} for verdict in graded):
        rating, reason = "hard", "partial"
    elif transfer:
        rating, reason = "easy", None
    else:
        rating, reason = "good", None

    if kind == "new" and rating == "easy":
        rating = "good"

    return MappedJudge(
        rating=rating,
        failure_reason=reason,
        downgrades=downgrades,
        rubric=cleaned,
        transfer_quote=transfer,
        parroting=parroting,
        off_topic=off_topic,
        observed=observed,
    )


def median_rating(ratings: list[str]) -> str:
    ordered = sorted(ratings, key=lambda rating: RATING_ORDER.index(rating))
    return ordered[len(ordered) // 2]
