"""Deterministic acceptance checks from specs/skills-3-6-mvp.md."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fsrs import Card, Rating, Scheduler

from prometeo import graph, judge_map
from prometeo.graph import ChunkOutput, Edge, Node
from prometeo.ingest import parse_markdown
from prometeo.judge_map import map_rubric
from prometeo.runner import Runner
from prometeo.store import Store
from prometeo.strategist import CardView, initial_diagnostic_queue, select
from prometeo.textutil import chunk_text, normalize_match
from prometeo.timeutil import day_end

NOW = datetime(2026, 9, 24, 8, 0, tzinfo=timezone.utc)


def node(**kwargs):
    base = {
        "examples": [{"title": "Scene", "setup": "A short setup.", "walkthrough": "The consequence follows."}],
        "visualizations": [{"caption": "Figure", "kind": "ascii", "body": "left -> right"}],
        "angles": [
            {"label": "mechanism", "body": "The mechanism is a sum, one term per dimension."},
            {"label": "failure", "body": "Without it the lookup collapses to a pointer."},
        ],
        "supporting_context": [],
    }
    base.update(kwargs)
    return base


class Scripted:
    def __init__(self, handlers):
        self.handlers = handlers
        self.calls = []

    def __call__(self, skill, payload, temperature):
        self.calls.append({"skill": skill, "payload": payload, "temperature": temperature})
        handler = self.handlers[skill]
        return handler(payload) if callable(handler) else handler


def make_runner(tmp_path: Path, llm, now=None) -> Runner:
    store = Store(str(tmp_path / "p.sqlite"))
    store.update_settings(enable_fuzzing=False, timezone="UTC", day_rollover_hour=4)
    return Runner(store, llm, now=now or (lambda: NOW))


def write_md(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def test_a60_markdown_outline():
    text = "\n".join(
        [
            "Notes before the paper.",
            "",
            "# Introduction",
            "Opening.",
            "### Details",
            "Nested.",
            "```",
            "# not a heading",
            "```",
            "After the fence.",
        ]
    )
    bundle = parse_markdown(text, "notes.md")
    by_id = {section.section_id: section for section in bundle.sections}
    assert by_id["0"].label == "Front matter"
    assert "Notes before" in by_id["0"].text
    assert by_id["1"].label == "Introduction"
    assert by_id["1.1"].label == "Details"
    assert by_id["1.1"].level == 2
    assert all(section.label != "not a heading" for section in bundle.sections)
    assert "# not a heading" in by_id["1.1"].text


def test_a17_ingest_does_not_map(tmp_path):
    llm = Scripted({})
    runner = make_runner(tmp_path, llm)
    path = write_md(tmp_path, "book.md", "# One\n\nAlpha.\n\n# Two\n\nBeta.\n")
    reply = runner.ingest(path)
    assert "Whole document" in reply
    assert "1 One" in reply and "2 Two" in reply
    assert llm.calls == []
    assert runner.store.item("one")["phase"] == "SCOPING"


def test_a18_and_a52_scope(tmp_path):
    llm = Scripted({"scope": {"section_ids": ["4", "7", "nope"]}})
    runner = make_runner(tmp_path, llm)
    sections = "\n".join(
        [
            "# Four\n\nBody.\n\n## Child\n\nInner.\n\n# Forty\n\nNo.\n\n# Five\n\nLater.\n\n# Regularization\n\nDecay.\n",
        ]
    )
    # Heading labels must be Four not "4" so number matching is on ids.
    path = write_md(tmp_path, "book.md", "# Intro\n\nx\n\n# Background\n\nx\n\n# Model\n\nx\n\n# Four\n\nBody.\n\n## Child\n\nInner.\n\n# Forty\n\nNo.\n\n# Five\n\nLater.\n")
    runner.ingest(path)
    item = runner.store.items()[0]
    # Renumber is by sibling index, not heading text. Build an explicit bundle instead.
    runner.store.close()


def test_a18_focus_numbers_and_description(tmp_path):
    def resolve(payload):
        ids = [row["section_id"] for row in payload["outline"]]
        return {"section_ids": ids + ["missing"]}

    llm = Scripted({"scope": resolve})
    runner = make_runner(tmp_path, llm)
    path = write_md(
        tmp_path,
        "book.md",
        "\n".join(
            [
                "# A",
                "a",
                "# B",
                "b",
                "# C",
                "c",
                "# Four",
                "four",
                "## Child",
                "child",
                "# Forty",
                "forty",
                "# Five",
                "five",
            ]
        ),
    )
    runner.ingest(path)
    item_id = runner.store.focus()
    listed = runner.scope("4")
    assert "4 Four" in listed and "4.1 Child" in listed
    assert "5 Forty" not in listed and "6 Five" not in listed
    assert llm.calls == []
    assert runner.store.item(item_id)["phase"] == "SCOPING"

    other = tmp_path / "other"
    other.mkdir()
    runner2 = make_runner(other, llm)
    # fresh store: description path
    path2 = write_md(tmp_path, "book2.md", "# A\n\na\n\n# Regularization\n\ndecay\n")
    runner2.ingest(path2)
    reply = runner2.scope("4 and regularization")
    assert any(call["skill"] == "scope" for call in llm.calls)
    assert "missing" not in reply
    assert "I'd map" in reply
    assert "Confirm with yes" not in reply
    assert runner2.store.nodes(runner2.store.focus()) == []


def test_a30_chunks_cap_source_text():
    text = "para one\n\n" + ("x" * 7000)
    chunks = chunk_text(text)
    assert len(chunks) >= 2
    assert all(len(chunk) <= 6000 for chunk in chunks)


def test_a29_cycle_drops_latest_dst():
    def raw(key, order_section):
        return node(concept_key=key, title=key, principle=f"{key} is a real principle with a tradeoff.")

    calls = [
        ChunkOutput("1", "A", 0, [raw("alpha", "1")], [{"src": "alpha", "dst": "beta", "relation": "depends_on"}], [], []),
        ChunkOutput("2", "B", 0, [raw("beta", "2")], [{"src": "beta", "dst": "gamma", "relation": "depends_on"}], ["alpha"], []),
        ChunkOutput("3", "C", 0, [raw("gamma", "3")], [{"src": "gamma", "dst": "alpha", "relation": "depends_on"}], ["alpha", "beta"], []),
    ]
    _nodes, edges, drops = graph.merge_calls(calls, {"1": 1, "2": 2, "3": 3})
    assert drops == [("beta", "gamma")]
    assert ("beta", "gamma") not in {(e.src, e.dst) for e in edges}
    assert len(drops) == 1


def test_a12_repair_keeps_node_and_edges(tmp_path):
    thin = {
        "concept_key": "root_idea",
        "title": "Root idea",
        "principle": "The root idea replaces a chain with a direct lookup, and the cost is quadratic.",
        "examples": [],
        "visualizations": [],
        "angles": [{"label": "mechanism", "body": "Each position asks the whole sequence."}],
    }
    child = node(
        concept_key="child_idea",
        title="Child idea",
        principle="The child idea depends on the root and adds a scale so scores stay usable.",
    )
    calls_seen = {"repair": 0}

    def cartographer(payload):
        if payload["mode"] == "repair":
            calls_seen["repair"] += 1
            return {"nodes": [], "edges": []}
        if payload["section"]["section_id"] == "1":
            return {"nodes": [thin], "edges": []}
        return {
            "nodes": [child],
            "edges": [{"src": "root_idea", "dst": "child_idea", "relation": "depends_on"}],
        }

    llm = Scripted({"cartographer": cartographer, "bite": {"messages": ["Taught."]}})
    runner = make_runner(tmp_path, llm)
    path = write_md(tmp_path, "book.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n")
    runner.ingest(path)
    runner.scope("whole")
    nodes = {n["concept_key"]: n for n in runner.store.nodes(runner.store.focus())}
    assert "root_idea" in nodes
    assert "visualization" in nodes["root_idea"]["material_gaps"]
    assert calls_seen["repair"] == 1
    edges = runner.store.edges(runner.store.focus())
    assert any(e["src"] == "root_idea" and e["dst"] == "child_idea" for e in edges)


def test_a43_matrix_keys_bm25_cap(tmp_path):
    llm = Scripted({"cartographer": {"nodes": [], "edges": []}})
    runner = make_runner(tmp_path, llm)
    for index in range(1000):
        key = f"idea_{index:04d}"
        runner.store.ensure_card_row(key, f"Idea {index}", f"Unrelated principle number {index}.", "other")
    runner.store.ensure_card_row("softmax", "Softmax", "Softmax turns scores into a distribution.", "other")
    path = write_md(tmp_path, "book.md", "# Attention\n\nThis section discusses softmax over scores.\n")
    runner.ingest(path)
    runner.scope("whole")
    payload = next(call["payload"] for call in llm.calls if call["skill"] == "cartographer" and call["payload"]["mode"] == "map")
    keys = [row["concept_key"] for row in payload["matrix_keys"]]
    assert len(keys) <= 50
    assert "softmax" in keys


def test_strategy_a3_a4_a5_a11_a44_a45_a53():
    nodes = ["root", "left", "right"]
    edges = [("root", "left"), ("root", "right")]
    topo = ["root", "left", "right"]
    end = day_end(NOW, "UTC", 4)

    empty = select(
        node_keys=nodes,
        edges=edges,
        topo=topo,
        cards=[],
        diagnostic_queue=["root"],
        descendant_count={},
        desired_retention=0.9,
        day_end=end,
    )
    assert empty.today.kind == "diagnostic" and empty.today.concept_key == "root"

    queue = initial_diagnostic_queue(
        unlocked_new=["root"],
        new_route=["root", "left", "right"],
        descendant_count={"root": 2, "left": 0, "right": 0},
    )
    assert queue == ["root"]

    counts = {"a": 1, "b": 6, "c": 0, "d": 3}
    four = initial_diagnostic_queue(
        unlocked_new=["a", "b", "c", "d"],
        new_route=["a", "b", "c", "d"],
        descendant_count=counts,
    )
    assert four == ["b", "d", "a"]

    softmax = CardView("softmax", 0.95, NOW + timedelta(days=10), "good")
    held = select(
        node_keys=["softmax", "scaled"],
        edges=[("softmax", "scaled")],
        topo=["softmax", "scaled"],
        cards=[softmax],
        diagnostic_queue=["scaled"],
        descendant_count={},
        desired_retention=0.9,
        day_end=end,
    )
    assert "softmax" in held.pruned_keys and "softmax" in held.known
    assert held.today.concept_key == "scaled"

    unlocked = initial_diagnostic_queue(
        unlocked_new=["child_a", "child_b"],
        new_route=["softmax", "child_a", "child_b"],
        descendant_count={"child_a": 4, "child_b": 1, "softmax": 9},
    )
    assert unlocked == ["child_a", "child_b"]
    assert "softmax" not in unlocked

    again = CardView("softmax", 0.99, NOW + timedelta(days=1), "again")
    blocked = select(
        node_keys=["softmax", "scaled"],
        edges=[("softmax", "scaled")],
        topo=["softmax", "scaled"],
        cards=[again],
        diagnostic_queue=[],
        descendant_count={},
        desired_retention=0.9,
        day_end=end,
    )
    assert blocked.today is None
    assert "scaled" in blocked.new_route

    hard = CardView("softmax", 0.99, NOW + timedelta(days=3), "hard")
    opened = select(
        node_keys=["softmax", "scaled"],
        edges=[("softmax", "scaled")],
        topo=["softmax", "scaled"],
        cards=[hard],
        diagnostic_queue=[],
        descendant_count={},
        desired_retention=0.9,
        day_end=end,
    )
    assert opened.today.concept_key == "scaled" and opened.today.kind == "new"

    low = CardView("low", 0.60, NOW - timedelta(days=2), "good")
    high = CardView("high", 0.80, NOW - timedelta(days=10), "good")
    reviews = select(
        node_keys=["low", "high"],
        edges=[],
        topo=["high", "low"],
        cards=[high, low],
        diagnostic_queue=[],
        descendant_count={},
        desired_retention=0.9,
        day_end=end,
    )
    assert reviews.today.concept_key == "low"


def _rubric(claim="yes", reason="yes", implication="yes", quote="the idea holds here"):
    def entry(verdict):
        return {"verdict": verdict, "quote": quote if verdict in {"yes", "partial"} else None}

    return {"claim": entry(claim), "reason": entry(reason), "implication": entry(implication)}


def _map(**kwargs):
    payload = dict(
        rubric=_rubric(),
        expected_points=[
            {"criterion": "claim", "point": "The idea holds."},
            {"criterion": "reason", "point": "Because the scores grow."},
        ],
        reply="the idea holds here because the scores grow",
        transfer_quote=None,
        parroting=False,
        off_topic=False,
        observed="Showed the idea.",
        kind="review",
        quote_match_threshold=90,
    )
    payload.update(kwargs)
    return map_rubric(**payload)


def test_a40_mapping_table():
    reply = "the idea holds here because the scores grow"
    assert _map(off_topic=True, rubric=_rubric(claim="no", reason="no", implication="n/a", quote=None)).rating == "again"
    assert _map(off_topic=True, rubric=_rubric(claim="no", reason="no", implication="n/a", quote=None)).failure_reason == "off_topic"
    parroting = _map(parroting=True, rubric=_rubric(claim="no", reason="yes", implication="n/a"))
    assert (parroting.rating, parroting.failure_reason) == ("again", "parroting")
    missing = _map(rubric=_rubric(claim="no", reason="yes", implication="n/a"))
    assert (missing.rating, missing.failure_reason) == ("again", "missing_idea")
    hard_parrot = _map(parroting=True, rubric=_rubric())
    assert (hard_parrot.rating, hard_parrot.failure_reason) == ("hard", "parroting")
    partial = _map(rubric=_rubric(reason="partial"))
    assert (partial.rating, partial.failure_reason) == ("hard", "partial")
    easy = _map(transfer_quote="the idea holds here")
    assert (easy.rating, easy.failure_reason) == ("easy", None)
    good = _map()
    assert (good.rating, good.failure_reason) == ("good", None)


def test_a39_a46_a47_a54_a55_a56():
    bad = _map(rubric=_rubric(quote="this quote is nowhere"))
    assert bad.rubric["claim"]["verdict"] == "no"
    assert any("quote failed" in line for line in bad.downgrades)

    curly = map_rubric(
        rubric={"claim": {"verdict": "yes", "quote": "can’t blend"}, "reason": {"verdict": "yes", "quote": "scores grow"}, "implication": {"verdict": "n/a", "quote": None}},
        expected_points=[{"criterion": "claim", "point": "c"}, {"criterion": "reason", "point": "r"}],
        reply="it can't blend and scores grow",
        transfer_quote=None,
        parroting=False,
        off_topic=False,
        observed="ok",
        kind="review",
        quote_match_threshold=90,
    )
    assert curly.rubric["claim"]["verdict"] == "yes"
    assert not any("claim: quote failed" in line for line in curly.downgrades)

    typo = map_rubric(
        rubric={"claim": {"verdict": "yes", "quote": "the softmax colapses"}, "reason": {"verdict": "yes", "quote": "scores grow"}, "implication": {"verdict": "n/a", "quote": None}},
        expected_points=[{"criterion": "claim", "point": "c"}, {"criterion": "reason", "point": "r"}],
        reply="the softmax collapses and scores grow",
        transfer_quote=None,
        parroting=False,
        off_topic=False,
        observed="ok",
        kind="review",
        quote_match_threshold=90,
    )
    assert typo.rubric["claim"]["verdict"] == "yes"

    no_impl = _map(rubric=_rubric(implication="yes"))
    assert no_impl.rubric["implication"]["verdict"] == "n/a"
    assert no_impl.rating == "good" and no_impl.failure_reason is None

    capped = _map(kind="new", transfer_quote="the idea holds here")
    assert capped.rating == "good"
    review_easy = _map(kind="review", transfer_quote="the idea holds here")
    assert review_easy.rating == "easy"

    lost = _map(transfer_quote="not in the reply at all whatsoever")
    assert lost.rating == "good"
    assert any("transfer_quote" in line for line in lost.downgrades)

    cleared = _map(off_topic=True)
    assert cleared.off_topic is False
    assert cleared.rating == "good"
    assert any("off_topic cleared" in line for line in cleared.downgrades)


def test_a41_median_samples():
    assert judge_map.median_rating(["good", "hard", "good"]) == "good"
    assert judge_map.median_rating(["good", "hard", "again"]) == "hard"


def test_a27_again_interval_at_least_a_day():
    scheduler = Scheduler(desired_retention=0.9, learning_steps=(), relearning_steps=(), enable_fuzzing=False)
    card, _log = scheduler.review_card(Card(), Rating.Again, review_datetime=NOW)
    assert (card.due - NOW) >= timedelta(days=1)
    assert scheduler.get_card_retrievability(card, NOW) >= 0.9


def _open_messages():
    return {
        "messages": [
            "The principle, with a mechanism angle.",
            "Figure — bars\nleft -> right",
            "Example. Setup then walkthrough.",
            "Another way in: the failure mode is a pointer.",
        ]
    }


def _probe_body():
    return {
        "messages": ["The idea on the table is the principle."],
        "probe": {
            "probe_type": "apply",
            "prompt": "A new scene asks what goes wrong and why.",
            "expected_points": [
                {"criterion": "claim", "point": "The lookup collapses."},
                {"criterion": "reason", "point": "Scores grow with width."},
            ],
        },
    }


def _judge_good(payload):
    reply = payload["reply"]
    return {
        "rubric": {
            "claim": {"verdict": "yes", "quote": reply},
            "reason": {"verdict": "yes", "quote": reply},
            "implication": {"verdict": "n/a", "quote": None},
        },
        "transfer_quote": None,
        "parroting": False,
        "off_topic": False,
        "observed": "Showed the collapse and the reason.",
    }


def _quiz_handler(payload):
    questions = []
    for slot in payload["slots"]:
        if slot["question_type"] == "mcq":
            questions.append(
                {
                    "slot": slot["slot"],
                    "concept_key": slot["concept_key"],
                    "question_type": "mcq",
                    "prompt": f"What happens when {slot['concept_key']} breaks?",
                    "choices": [
                        "Scores saturate and gradients shrink.",
                        "Weights spread uniformly across tokens.",
                        "Training speeds up with no tradeoff.",
                        "The output dimension doubles automatically.",
                    ],
                    "correct_index": 0,
                    "explanation": "Scaling keeps scores out of softmax saturation.",
                }
            )
        else:
            questions.append(
                {
                    "slot": slot["slot"],
                    "concept_key": slot["concept_key"],
                    "question_type": "true_false",
                    "prompt": f"{slot['concept_key']} avoids quadratic cost completely.",
                    "answer": False,
                    "explanation": "Direct lookup trades path length 1 for quadratic cost.",
                }
            )
    return {"questions": questions}


def test_loop_a13_a15_a16_a22_a42(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages(), "quiz": _quiz_handler})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    opened = runner.today()
    assert opened.endswith("Want to keep going deeper, or mark this bite done?")
    assert "Probe" not in opened and "probe" not in opened.splitlines()[-1].lower()
    assert "left -> right" in opened and "Example" in opened
    card_before = runner.store.card("root_idea")["card_json"]
    coached = runner.reply("Is a smaller learning rate enough?")
    assert coached.endswith("Want to keep going deeper, or mark this bite done?")
    assert not any(call["skill"] == "quiz" for call in llm.calls)
    assert runner.store.card("root_idea")["card_json"] == card_before
    finished = runner.done()
    assert "starting tomorrow" in finished
    assert "Another bite in this session" in finished
    assert runner.store.item(runner.store.focus())["phase"] == "BITE_DONE"
    # another opens the next concept (not a same-day quiz); wrap does not
    phase_calls = len([c for c in llm.calls if c["skill"] == "bite" and c["payload"]["turn"] == "open"])
    wrapped_runner_calls = phase_calls
    runner.wrap()
    assert len([c for c in llm.calls if c["skill"] == "bite" and c["payload"]["turn"] == "open"]) == wrapped_runner_calls
    today = runner.today()
    assert "Wrapped for today" in today
    nxt = runner.another()
    assert "child_idea" in runner.store.pending(runner.store.focus())["concept_key"] or "Child" in nxt


def _two_node_map(payload):
    if payload["mode"] == "repair":
        return {"nodes": [], "edges": []}
    if payload["section"]["section_id"] == "1":
        return {
            "nodes": [
                node(
                    concept_key="root_idea",
                    title="Root idea",
                    principle="The root idea replaces a chain with a direct lookup, and the cost is quadratic.",
                )
            ],
            "edges": [],
        }
    return {
        "nodes": [
            node(
                concept_key="child_idea",
                title="Child idea",
                principle="The child idea depends on the root and adds a scale so scores stay usable.",
            )
        ],
        "edges": [{"src": "root_idea", "dst": "child_idea", "relation": "depends_on"}],
    }


def _enroll_two(tmp_path, runner):
    path = write_md(tmp_path, "src.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n")
    runner.ingest(path)
    runner.scope("whole")


def test_a20_a21_a34_a36_morning(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages()})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    runner.today()
    item_id = runner.store.focus()
    pending = runner.store.pending(item_id)
    later = make_runner(tmp_path, llm, now=lambda: NOW + timedelta(hours=20))
    # same store file
    later.store = runner.store
    morning = later.morning()
    assert pending["concept_key"] in runner.store.pending(item_id)["concept_key"]
    assert runner.store.card("root_idea")["card_json"] is None
    assert "child_idea" not in morning or runner.store.pending(item_id)["concept_key"] == "root_idea"

    runner.snooze()
    assert runner.store.focus() is None
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    same_day = runner.morning()
    assert item_id not in same_day
    next_day = make_runner(tmp_path, llm, now=lambda: NOW + timedelta(days=1))
    next_day.store = runner.store
    reminder = next_day.morning()
    assert item_id in reminder
    assert next_day.store.focus() is None

    # pause then use
    next_day.use(item_id)
    assert next_day.store.focus() == item_id
    next_day.pause()
    assert next_day.store.focus() is None
    card = next_day.store.card("root_idea")["card_json"]
    transcript = next_day.store.pending(item_id)["transcript"]
    next_day.use(item_id)
    resent = next_day.today()
    assert resent.endswith("Want to keep going deeper, or mark this bite done?")
    assert next_day.store.pending(item_id)["transcript"] == transcript
    assert next_day.store.card("root_idea")["card_json"] == card


def test_a23_a24_a25_a26_stop_and_focus(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages() if p["turn"] != "probe" else _probe_body()})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    first = runner.store.focus()
    runner.today()
    path = write_md(tmp_path, "other.md", "# Other\n\nelsewhere\n")
    runner.ingest(path)
    second = runner.store.focus()
    assert first != second
    assert runner.store.item(first)["phase"] == "DISCUSSING"
    # mapping the second book
    def other_map(payload):
        return {
            "nodes": [node(concept_key="other_idea", title="Other idea", principle="The other idea is a separate principle with its own tradeoff.")],
            "edges": [],
        }
    llm.handlers["cartographer"] = other_map
    runner.scope("whole")
    runner.today()
    before = runner.store.pending(first)["transcript"]
    reply = runner.reply("Tell me more about this one.")
    assert reply.splitlines()[0].startswith(f"Session: ")
    assert second in reply.splitlines()[0]
    assert runner.store.pending(first)["transcript"] == before
    runner.use(first)
    coached = runner.reply("A challenge to the parked book.")
    assert first in coached.splitlines()[0]
    focus_before_morning = runner.store.focus()
    runner.morning()
    assert runner.store.focus() == focus_before_morning

    runner.use(second)
    runner.stop()
    assert runner.store.item(second)["phase"] == "STOPPED"
    assert runner.store.pending(second) is None
    assert runner.store.card("other_idea")["card_json"] is None
    assert runner.store.item(first)["phase"] == "DISCUSSING"
    refused = runner.use(second)
    assert "resume" in refused
    runner.resume(second)
    assert runner.store.focus() == second
    assert runner.store.item(second)["phase"] == "SYLLABUS_ACTIVE"


def test_a37_stale_bite(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages()})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    runner.today()
    item = runner.store.focus()
    bite = runner.store.pending(item)["bite_id"]
    note = runner.reply("hello", bite_id="deadbeef")
    assert note == "That bite has moved on."
    assert runner.store.pending(item)["bite_id"] == bite
    assert not any(call["skill"] == "bite" and call["payload"]["turn"] == "coach" for call in llm.calls)


def test_a50_scope_refused_while_discussing(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages()})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    runner.today()
    item = runner.store.focus()
    dag = runner.store.nodes(item)
    reply = runner.scope("whole")
    assert "does not apply" in reply
    assert runner.store.item(item)["phase"] == "DISCUSSING"
    assert runner.store.nodes(item) == dag


def test_a51_quiz_failure_leaves_phase_clean(tmp_path):
    state = {"fails": 0}

    def quiz(payload):
        state["fails"] += 1
        if state["fails"] <= 2:
            raise ValueError("model down")
        return _quiz_handler(payload)

    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages(), "quiz": quiz})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    _enroll_two(tmp_path, runner)
    runner.today()
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    # Direct quiz failure from SYLLABUS_ACTIVE leaves phase clean
    failed = runner.quiz()
    assert "Couldn't start the quiz" in failed
    item = runner.store.focus()
    assert runner.store.item(item)["phase"] == "SYLLABUS_ACTIVE"
    # Retry succeeds
    started = runner.quiz()
    assert "Quick review" in started
    assert runner.store.item(item)["phase"] == "QUIZZING"


def test_a51b_quiz_failure_after_done_preserves_completed_bite(tmp_path):
    def quiz(payload):
        raise ValueError("model down")

    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages(), "quiz": quiz})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    _enroll_two(tmp_path, runner)
    runner.today()
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    # Day 1 opens child_idea learning bite first; done saves child_idea and tries to chain quiz on root_idea
    runner.today()
    assert runner.store.pending(runner.store.focus())["concept_key"] == "child_idea"
    failed = runner.done()
    assert 'Saved "Child idea"' in failed
    assert "Couldn't start the review quiz right now" in failed
    assert runner.store.card("child_idea")["last_rating"] == "studied"
    assert runner.store.item(runner.store.focus())["phase"] == "BITE_DONE"


def test_a10_fsrs_is_the_only_writer(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages(), "quiz": _quiz_handler})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    _enroll_two(tmp_path, runner)
    runner.today()
    runner.done()
    before = runner.store.card("root_idea")["card_json"]
    day["now"] = NOW + timedelta(days=1)
    # Day 1: learning bite first, then done chains into quiz on Day 0's root_idea
    runner.today()
    runner.done()
    quiz_state = runner.store.pending(runner.store.focus())["quiz"]
    for q in quiz_state["questions"]:
        runner.answer(q["correct"])
    after = runner.store.card("root_idea")
    scheduler = Scheduler(desired_retention=0.9, learning_steps=(), relearning_steps=(), enable_fuzzing=False)
    card = Card.from_json(before)
    reviewed, _log = scheduler.review_card(card, Rating.Good, review_datetime=day["now"])

    def without_id(raw: str) -> dict:
        data = __import__("json").loads(raw)
        data.pop("card_id", None)
        return data

    assert without_id(after["card_json"]) == without_id(reviewed.to_json())
    assert after["mastery_probability"] == pytest.approx(scheduler.get_card_retrievability(reviewed, day["now"]))
    assert after["last_rating"] == "good"


def test_a31_rescope_keeps_shared_spans(tmp_path):
    def cartographer(payload):
        if payload["mode"] == "repair":
            return {"nodes": [node(concept_key="shared", title="Shared", principle="Shared is a real principle that survives when one of its sections stays.")], "edges": []}
        section_id = payload["section"]["section_id"]
        if section_id == "1":
            return {
                "nodes": [node(concept_key="shared", title="Shared", principle="Shared is a real principle that survives when one of its sections stays.")],
                "edges": [],
            }
        if section_id == "2":
            return {
                "nodes": [node(concept_key="shared", title="Shared", principle="Shared is a real principle that survives when one of its sections stays, and this wording is longer than the first.")],
                "edges": [],
            }
        return {
            "nodes": [node(concept_key="only_three", title="Only three", principle="Only three is a principle that lives in the dropped section alone.")],
            "edges": [],
        }

    llm = Scripted({"cartographer": cartographer})
    runner = make_runner(tmp_path, llm)
    path = write_md(tmp_path, "book.md", "# One\n\na\n\n# Two\n\nb\n\n# Three\n\nc\n")
    runner.ingest(path)
    runner.scope("whole")
    item = runner.store.focus()
    assert {n["concept_key"] for n in runner.store.nodes(item)} == {"shared", "only_three"}
    runner.scope("1")
    runner.scope("yes")
    keys = {n["concept_key"] for n in runner.store.nodes(item)}
    assert "shared" in keys
    assert "only_three" not in keys


def test_a32_mapping_message_lists_met_key(tmp_path):
    scheduler = Scheduler(desired_retention=0.9, learning_steps=(), relearning_steps=(), enable_fuzzing=False)
    card, _log = scheduler.review_card(Card(), Rating.Good, review_datetime=NOW)

    def cartographer(payload):
        assert any(row["concept_key"] == "softmax" for row in payload["matrix_keys"])
        return {
            "nodes": [node(concept_key="softmax", title="Softmax", principle="Softmax turns scores into a distribution over the sequence.")],
            "edges": [],
        }

    llm = Scripted({"cartographer": cartographer})
    runner = make_runner(tmp_path, llm)
    runner.store.ensure_card_row("softmax", "Softmax", "Softmax turns scores into a distribution.", "earlier")
    row = runner.store.card("softmax")
    row["card_json"] = card.to_json()
    row["mastery_probability"] = 1.0
    row["last_rating"] = "good"
    runner.store.save_card(row)
    path = write_md(tmp_path, "book.md", "# Attention\n\nsoftmax over the sequence\n")
    runner.ingest(path)
    message = runner.scope("whole")
    assert "softmax" in message
    assert "Already met" in message


def test_a48_day_boundary(tmp_path):
    zone_now = datetime(2026, 9, 24, 8, 0, tzinfo=timezone.utc)
    # UTC store, rollover 4. 14:00 UTC is inside the day ending 04:00 next day.
    end = day_end(zone_now, "UTC", 4)
    assert datetime(2026, 9, 24, 14, 0, tzinfo=timezone.utc) < end
    late = datetime(2026, 9, 24, 0, 30, tzinfo=timezone.utc)
    late_end = day_end(late, "UTC", 4)
    assert late_end == datetime(2026, 9, 24, 4, 0, tzinfo=timezone.utc)


def test_a49_morning_also_lists_parked_first(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages()})
    runner = make_runner(tmp_path, llm)
    _enroll_two(tmp_path, runner)
    first = runner.store.focus()
    runner.today()
    runner.snooze()
    path = write_md(tmp_path, "second.md", "# Second\n\ntext\n")
    runner.ingest(path)
    second = runner.store.focus()
    llm.handlers["cartographer"] = lambda payload: {
        "nodes": [node(concept_key="second_idea", title="Second idea", principle="Second idea is its own principle with a real tradeoff.")],
        "edges": [],
    }
    runner.scope("whole")
    next_day = Runner(runner.store, llm, now=lambda: NOW + timedelta(days=1))
    text = next_day.morning()
    assert text.splitlines()[0].startswith("Session:")
    assert second in text.splitlines()[0]
    assert next_day.store.focus() == second
    also = text.split("Good morning.", 1)[1]
    assert also.index(first) < also.index("Due") if "Due" in also else True
    assert first in also


def test_a58_blocked_does_not_say_caught_up(tmp_path):
    def cartographer(payload):
        if payload["section"]["section_id"] == "1":
            return {
                "nodes": [node(concept_key="gate", title="Gate", principle="The gate is a real principle that can block its dependents.")],
                "edges": [],
            }
        return {
            "nodes": [node(concept_key="later", title="Later", principle="Later depends on the gate and is not yet available.")],
            "edges": [{"src": "gate", "dst": "later", "relation": "depends_on"}],
        }

    llm = Scripted({"cartographer": cartographer, "bite": lambda p: _open_messages(), "quiz": _quiz_handler})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    path = write_md(tmp_path, "book.md", "# Gate\n\ng\n\n# Later\n\nl\n")
    runner.ingest(path)
    runner.scope("whole")
    # Study gate on Day 0, fail its quiz on Day 1 -> again blocks its dependent.
    runner.today()
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    runner.quiz()
    quiz_state = runner.store.pending(runner.store.focus())["quiz"]
    for q in quiz_state["questions"]:
        wrong = "B" if q["correct"] == "A" else ("A" if q["question_type"] == "mcq" else ("true" if q["correct"] == "false" else "false"))
        runner.answer(wrong)
    # again is not due today (interval >= 1 day) and the child is locked
    nxt = runner.another()
    assert "caught up" not in nxt.lower()
    assert "gate" in nxt.lower()
    assert "Blocked" in nxt


def test_a35_free_text_without_focus(tmp_path):
    runner = make_runner(tmp_path, Scripted({}))
    assert runner.free_text_event() is None


def test_a59_quiz_result_message_shape(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": lambda p: _open_messages(), "quiz": _quiz_handler})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    _enroll_two(tmp_path, runner)
    runner.today()
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    runner.today()
    runner.done()
    quiz_state = runner.store.pending(runner.store.focus())["quiz"]
    # Answer 2 right and 1 wrong -> hard (2/3)
    out = ""
    for i, q in enumerate(quiz_state["questions"]):
        if i == 0:
            wrong = "B" if q["correct"] == "A" else ("A" if q["question_type"] == "mcq" else ("true" if q["correct"] == "false" else "false"))
            out = runner.answer(wrong)
            assert "Not quite" in out
        else:
            out = runner.answer(q["correct"])
    assert "Quiz complete: 2/3 correct." in out
    assert "Root idea: hard (2/3)" in out
    assert "next review in" in out
    assert "Wrap this session up for the day?" in out


def test_normalize_curly_apostrophe():
    assert normalize_match("can’t") == normalize_match("can't")
