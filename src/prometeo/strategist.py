"""Skill 4 — route, prune, unlock, diagnostics. No model call."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


RATING_ORDER = {"again": 0, "hard": 1, "good": 2, "easy": 3}


@dataclass
class CardView:
    concept_key: str
    mastery_probability: float
    due: datetime
    last_rating: str


@dataclass
class Today:
    kind: str
    concept_key: str


@dataclass
class Strategy:
    pruned_keys: list[str]
    known: list[str]
    new_route: list[str]
    due_reviews: list[str]
    diagnostics: list[str]
    today: Today | None
    blockers: list[tuple[str, datetime]]


def select(
    *,
    node_keys: list[str],
    edges: list[tuple[str, str]],
    topo: list[str],
    cards: list[CardView],
    diagnostic_queue: list[str],
    descendant_count: dict[str, int],
    desired_retention: float,
    day_end: datetime,
) -> Strategy:
    by_card = {card.concept_key: card for card in cards}
    present = set(node_keys)
    preds: dict[str, list[str]] = {key: [] for key in node_keys}
    for src, dst in edges:
        if src in present and dst in present:
            preds[dst].append(src)

    pruned = [key for key in node_keys if key in by_card]
    known = [
        key
        for key in pruned
        if by_card[key].last_rating in {"good", "easy"}
        and by_card[key].mastery_probability >= desired_retention
    ]
    due = [key for key in pruned if by_card[key].due < day_end]
    due.sort(key=lambda key: (by_card[key].mastery_probability, by_card[key].due, key))

    def unlocked(key: str) -> bool:
        if key in by_card:
            return False
        return all(pred in by_card and by_card[pred].last_rating != "again" for pred in preds.get(key, []))

    new_route = [key for key in topo if key not in by_card]
    unlocked_new = [key for key in new_route if unlocked(key)]
    diagnostics = [key for key in diagnostic_queue if key in present and key not in by_card]

    today: Today | None = None
    if diagnostics:
        today = Today("diagnostic", diagnostics[0])
    elif due:
        today = Today("review", due[0])
    elif unlocked_new:
        today = Today("new", unlocked_new[0])

    blockers: list[tuple[str, datetime]] = []
    if today is None and new_route:
        blocking = set()
        for key in new_route:
            for pred in preds.get(key, []):
                card = by_card.get(pred)
                if card is not None and card.last_rating == "again":
                    blocking.add(pred)
        blockers = sorted(((key, by_card[key].due) for key in blocking), key=lambda item: item[0])

    return Strategy(
        pruned_keys=pruned,
        known=known,
        new_route=new_route,
        due_reviews=due,
        diagnostics=diagnostics,
        today=today,
        blockers=blockers,
    )


def initial_diagnostic_queue(
    *,
    unlocked_new: list[str],
    new_route: list[str],
    descendant_count: dict[str, int],
) -> list[str]:
    position = {key: index for index, key in enumerate(new_route)}
    ranked = sorted(unlocked_new, key=lambda key: (-descendant_count.get(key, 0), position.get(key, 10**9), key))
    return ranked[:3]
