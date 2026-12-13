"""Acceptance tests for the two-part spaced-quiz learning framework (specs/spaced-quiz-framework.md)."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone

import pytest
from fsrs import Card

from prometeo import quiz_map
from prometeo.jsonout import buttons_for
from prometeo.runner import Runner
from prometeo.skills import validate_quiz
from prometeo.store import Store
from test_acceptance import NOW, Scripted, _open_messages, node, write_md


def _multi_node_map(count: int):
    def handler(payload):
        if payload["mode"] == "repair":
            return {"nodes": [], "edges": []}
        sid = int(payload["section"]["section_id"])
        return {
            "nodes": [
                node(
                    concept_key=f"concept_{sid}",
                    title=f"Concept {sid}",
                    principle=f"Principle {sid} explains mechanism {sid} and its tradeoff.",
                )
            ],
            "edges": [],
        }

    return handler


def _quiz_llm(payload):
    questions = []
    for slot in payload["slots"]:
        idx = slot["slot"]
        key = slot["concept_key"]
        if slot["question_type"] == "mcq":
            questions.append(
                {
                    "slot": idx,
                    "concept_key": key,
                    "question_type": "mcq",
                    "prompt": f"Scenario {idx} for {key}: what breaks when the constraint is violated?",
                    "choices": [
                        f"Correct mechanism outcome for {key} ({idx})",
                        f"Plausible misconception A for {key} ({idx})",
                        f"Plausible misconception B for {key} ({idx})",
                        f"Plausible misconception C for {key} ({idx})",
                    ],
                    "correct_index": 0,
                    "explanation": f"Principle of {key} directly implies this outcome.",
                }
            )
        else:
            questions.append(
                {
                    "slot": idx,
                    "concept_key": key,
                    "question_type": "true_false",
                    "prompt": f"Claim {idx}: {key} eliminates all tradeoffs at zero cost.",
                    "answer": False,
                    "explanation": f"Principle of {key} always carries a tradeoff.",
                }
            )
    return {"questions": questions}


def _make_runner(tmp_path, llm, clock, seed=42) -> Runner:
    store = Store(str(tmp_path / "p.sqlite"))
    store.update_settings(enable_fuzzing=False, timezone="UTC", day_rollover_hour=4)
    return Runner(store, llm, now=lambda: clock["now"], rng=random.Random(seed))


def _enroll_n(tmp_path, runner, n: int) -> str:
    body = "\n\n".join(f"# Section {i}\n\nText for section {i}." for i in range(1, n + 1))
    path = write_md(tmp_path, f"book_{n}.md", body)
    runner.ingest(path)
    runner.scope("whole")
    return runner.store.focus()


def test_qa1_qa2_done_schedules_tomorrow_and_never_quizzes_same_day(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _multi_node_map(3), "bite": lambda p: _open_messages(), "quiz": _quiz_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_n(tmp_path, runner, 3)

    opened = runner.today()
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    assert opened.endswith("Want to keep going deeper, or mark this bite done?")

    # Coaching works without touching cards
    runner.reply("Can you explain the failure mode?")
    assert runner.store.card("concept_1")["card_json"] is None

    # Done saves concept_1 for tomorrow (not today!)
    finished = runner.done()
    assert "starting tomorrow" in finished
    assert runner.store.item(item_id)["phase"] == "BITE_DONE"
    card_row = runner.store.card("concept_1")
    assert card_row["last_rating"] == "studied"
    assert card_row["mastery_probability"] == 0.0
    fsrs_card = Card.from_json(card_row["card_json"])
    assert fsrs_card.due == datetime(2026, 9, 25, 4, 0, tzinfo=timezone.utc)

    # Not due today -> quiz says nothing due, another opens concept_2 (learning bite)
    assert "No reviews are due right now" in runner.quiz()
    nxt = runner.another()
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    assert runner.store.pending(item_id)["concept_key"] == "concept_2"
    assert not any(c["skill"] == "quiz" for c in llm.calls)


def test_qa3_qa4_quiz_planning_scales_across_due_counts():
    # 1 due concept -> 3 questions (capped by max_per_concept=3), mixing mcq & true_false
    one = quiz_map.plan_quiz(["c1"], {})
    assert len(one) == 3
    assert {s["question_type"] for s in one} == {"mcq", "true_false"}

    # 2 due concepts -> 4 questions (2 each), interleaved
    two = quiz_map.plan_quiz(["c1", "c2"], {})
    assert len(two) == 4
    assert [s["concept_key"] for s in two] == ["c1", "c2", "c1", "c2"]

    # 3 due concepts -> 4 questions (2 on most urgent, 1 each on the others)
    three = quiz_map.plan_quiz(["c1", "c2", "c3"], {})
    assert len(three) == 4
    assert [s["concept_key"] for s in three].count("c1") == 2

    # 6 due concepts -> 5 questions (1 each on top 5 most urgent)
    six = quiz_map.plan_quiz([f"c{i}" for i in range(1, 7)], {})
    assert len(six) == 5
    assert [s["concept_key"] for s in six] == ["c1", "c2", "c3", "c4", "c5"]
    assert "true_false" in {s["question_type"] for s in six}
    assert "mcq" in {s["question_type"] for s in six}


def test_qa5_mcq_shuffling_removes_position_bias():
    slots = [{"slot": i, "concept_key": f"c{i}", "question_type": "mcq"} for i in range(8)]
    raw = [
        {
            "slot": i,
            "concept_key": f"c{i}",
            "question_type": "mcq",
            "prompt": f"Q{i}",
            "choices": [f"RIGHT_{i}", f"W1_{i}", f"W2_{i}", f"W3_{i}"],
            "correct_index": 0,
            "explanation": "Because.",
        }
        for i in range(8)
    ]
    finalized = quiz_map.finalize_questions(raw, slots, {}, rng=random.Random(123))
    positions = {q["correct"] for q in finalized}
    assert len(positions) >= 3  # Not stuck at A!
    for i, q in enumerate(finalized):
        idx = quiz_map.MCQ_LABELS.index(q["correct"])
        assert q["choices"][idx] == f"RIGHT_{i}"


def test_qa6_qa7_lenient_parsing_and_invalid_input_does_not_advance(tmp_path):
    mcq = {"question_type": "mcq", "choices": ["Alpha idea", "Beta idea", "Gamma idea", "Delta idea"]}
    assert quiz_map.parse_answer("b", mcq) == "B"
    assert quiz_map.parse_answer("B.", mcq) == "B"
    assert quiz_map.parse_answer("(c)", mcq) == "C"
    assert quiz_map.parse_answer("option d", mcq) == "D"
    assert quiz_map.parse_answer("2", mcq) == "B"
    assert quiz_map.parse_answer("Gamma idea", mcq) == "C"
    assert quiz_map.parse_answer("not sure what this means", mcq) is None

    tf = {"question_type": "true_false", "choices": None}
    assert quiz_map.parse_answer("true", tf) == "true"
    assert quiz_map.parse_answer("T", tf) == "true"
    assert quiz_map.parse_answer("vero", tf) == "true"
    assert quiz_map.parse_answer("false", tf) == "false"
    assert quiz_map.parse_answer("F", tf) == "false"
    assert quiz_map.parse_answer("falso", tf) == "false"
    assert quiz_map.parse_answer("it's false!", tf) == "false"
    assert quiz_map.parse_answer("can you give me a hint?", tf) is None

    # In the runner, unparseable input does NOT advance or count wrong
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _multi_node_map(2), "bite": lambda p: _open_messages(), "quiz": _quiz_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_n(tmp_path, runner, 2)
    runner.today()
    runner.done()
    clock["now"] = NOW + timedelta(days=1)
    runner.today()
    runner.done()
    nudge = runner.answer("wait what does this mean?")
    assert "Please answer" in nudge
    pending = runner.store.pending(item_id)
    assert pending["quiz"]["current_index"] == 0
    assert pending["quiz"]["answers"] == []


def test_qa8_qa9_multiday_spaced_repetition_and_zero_llm_during_answering(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _multi_node_map(3), "bite": lambda p: _open_messages(), "quiz": _quiz_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_n(tmp_path, runner, 3)

    # Day 0: study concept_1 and concept_2
    runner.today()
    runner.done()
    runner.another()
    runner.done()
    assert runner.store.card("concept_1")["last_rating"] == "studied"
    assert runner.store.card("concept_2")["last_rating"] == "studied"

    # Day 1: Part 1 opens concept_3 as a NEW learning bite BEFORE quizzing earlier concepts!
    clock["now"] = NOW + timedelta(days=1)
    bite_out = runner.today()
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    assert runner.store.pending(item_id)["concept_key"] == "concept_3"
    assert "Want to keep going deeper" in bite_out

    # Finishing Part 1 with `done` saves concept_3 for tomorrow AND immediately launches Part 2 (QUIZZING)
    # on concept_1 and concept_2 ONLY (never concept_3, which was just studied today).
    started = runner.done()
    assert 'Saved "Concept 3"' in started
    assert "4 questions from topics you studied earlier" in started
    assert runner.store.item(item_id)["phase"] == "QUIZZING"
    assert runner.store.card("concept_3")["last_rating"] == "studied"
    quiz_concepts = {q["concept_key"] for q in runner.store.pending(item_id)["quiz"]["questions"]}
    assert quiz_concepts == {"concept_1", "concept_2"}
    assert "concept_3" not in quiz_concepts
    quiz_calls_before = sum(1 for c in llm.calls if c["skill"] == "quiz")
    assert quiz_calls_before == 1

    # Check inline buttons match the current question type
    q0 = runner.store.pending(item_id)["quiz"]["questions"][0]
    btns = buttons_for(runner.store, "done")
    if q0["question_type"] == "mcq":
        assert [b["arg"] for b in btns] == ["A", "B", "C", "D"]
    else:
        assert [b["arg"] for b in btns] == ["true", "false"]

    # Answer all 4 questions: concept_1 gets 2/2 (good), concept_2 gets 1/2 (hard)
    seen_c2_wrong = False
    out = ""
    for _ in range(4):
        quiz_state = runner.store.pending(item_id)["quiz"]
        q = quiz_state["questions"][quiz_state["current_index"]]
        if q["concept_key"] == "concept_2" and not seen_c2_wrong:
            seen_c2_wrong = True
            wrong = "B" if q["correct"] == "A" else ("A" if q["question_type"] == "mcq" else ("true" if q["correct"] == "false" else "false"))
            out = runner.answer(wrong)
            assert "Not quite" in out
        else:
            out = runner.answer(q["correct"])
            assert "Correct" in out

    # Zero extra LLM calls while grading all 4 answers!
    assert sum(1 for c in llm.calls if c["skill"] == "quiz") == 1
    assert runner.store.item(item_id)["phase"] == "BITE_DONE"
    assert "Quiz complete: 3/4 correct." in out
    assert runner.store.card("concept_1")["last_rating"] == "good"
    assert runner.store.card("concept_2")["last_rating"] == "hard"

    # Day 3: All 3 concepts are already studied (no new concepts left), so today() goes straight to QUIZZING!
    c1_due_1 = Card.from_json(runner.store.card("concept_1")["card_json"]).due
    assert (c1_due_1 - clock["now"]).total_seconds() >= 86400 * 1.5
    clock["now"] = c1_due_1 + timedelta(hours=1)
    day3 = runner.today()
    assert runner.store.item(item_id)["phase"] == "QUIZZING"
    assert "Quick review" in day3
    # Confirm recent_prompts were sent to the quiz generator to avoid repeating questions
    latest_quiz_call = [c for c in llm.calls if c["skill"] == "quiz"][-1]
    assert latest_quiz_call["payload"]["concepts"]["concept_1"]["recent_prompts"]
    while runner.store.item(item_id)["phase"] == "QUIZZING":
        quiz_state = runner.store.pending(item_id)["quiz"]
        q = quiz_state["questions"][quiz_state["current_index"]]
        runner.answer(q["correct"])
    c1_due_2 = Card.from_json(runner.store.card("concept_1")["card_json"]).due
    assert (c1_due_2 - clock["now"]).total_seconds() >= 86400 * 7


def test_qa10_pause_snooze_use_mid_quiz_preserves_progress_without_card_write(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _multi_node_map(2), "bite": lambda p: _open_messages(), "quiz": _quiz_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_n(tmp_path, runner, 2)
    runner.today()
    runner.done()
    clock["now"] = NOW + timedelta(days=1)
    runner.today()
    runner.done()

    # Answer question 1 of 3, then pause
    q0 = runner.store.pending(item_id)["quiz"]["questions"][0]
    runner.answer(q0["correct"])
    assert runner.store.pending(item_id)["quiz"]["current_index"] == 1
    assert runner.store.card("concept_1")["last_rating"] == "studied"  # Not rated yet!

    runner.pause()
    assert runner.store.focus() is None
    assert runner.store.item(item_id)["phase"] == "QUIZZING"

    # Re-focus -> resumes at Question 2 of 3
    resumed = runner.use(item_id)
    assert "Question 2 of 3" in resumed
    assert runner.store.pending(item_id)["quiz"]["current_index"] == 1
    assert runner.store.card("concept_1")["last_rating"] == "studied"


def test_qa11_review_refresher_does_not_inflate_stability(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _multi_node_map(2), "bite": lambda p: _open_messages(), "quiz": _quiz_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_n(tmp_path, runner, 2)

    runner.today()
    runner.done()
    clock["now"] = NOW + timedelta(days=1)
    runner.today()
    runner.done()
    while runner.store.item(item_id)["phase"] == "QUIZZING":
        q = runner.store.pending(item_id)["quiz"]["questions"][runner.store.pending(item_id)["quiz"]["current_index"]]
        runner.answer(q["correct"])
    card_before = Card.from_json(runner.store.card("concept_1")["card_json"])
    assert runner.store.card("concept_1")["last_rating"] == "good"

    # Manually open refresher bite and finish with done -> due moves to tomorrow, stability untouched
    runner.review("concept_1")
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    refreshed = runner.done()
    assert "Refreshed" in refreshed
    card_after = Card.from_json(runner.store.card("concept_1")["card_json"])
    assert card_after.stability == card_before.stability
    assert card_after.due == datetime(2026, 9, 26, 4, 0, tzinfo=timezone.utc)


def test_validate_quiz_rejects_bad_payloads():
    slots = [
        {"slot": 0, "concept_key": "c1", "question_type": "mcq"},
        {"slot": 1, "concept_key": "c1", "question_type": "true_false"},
    ]
    # Wrong count
    with pytest.raises(ValueError, match="exactly 2"):
        validate_quiz({"questions": []}, slots)
    # Non-boolean true_false answer
    with pytest.raises(ValueError, match="boolean"):
        validate_quiz(
            {
                "questions": [
                    {
                        "slot": 0,
                        "concept_key": "c1",
                        "question_type": "mcq",
                        "prompt": "Q?",
                        "choices": ["a", "b", "c", "d"],
                        "correct_index": 0,
                        "explanation": "Why.",
                    },
                    {
                        "slot": 1,
                        "concept_key": "c1",
                        "question_type": "true_false",
                        "prompt": "Claim.",
                        "answer": "false",
                        "explanation": "Why.",
                    },
                ]
            },
            slots,
        )
    # Duplicate choices
    with pytest.raises(ValueError, match="4 distinct"):
        validate_quiz(
            {
                "questions": [
                    {
                        "slot": 0,
                        "concept_key": "c1",
                        "question_type": "mcq",
                        "prompt": "Q?",
                        "choices": ["same", "SAME", "c", "d"],
                        "correct_index": 0,
                        "explanation": "Why.",
                    },
                    {
                        "slot": 1,
                        "concept_key": "c1",
                        "question_type": "true_false",
                        "prompt": "Claim.",
                        "answer": True,
                        "explanation": "Why.",
                    },
                ]
            },
            slots,
        )


def test_rate_concept_boundaries():
    assert quiz_map.rate_concept(1, 1) == ("good", None)
    assert quiz_map.rate_concept(0, 1) == ("again", "missed_quiz")
    assert quiz_map.rate_concept(2, 2) == ("good", None)
    assert quiz_map.rate_concept(1, 2) == ("hard", "partial")
    assert quiz_map.rate_concept(0, 2) == ("again", "missed_quiz")
    assert quiz_map.rate_concept(3, 3) == ("good", None)
    assert quiz_map.rate_concept(2, 3) == ("hard", "partial")
    assert quiz_map.rate_concept(1, 3) == ("again", "missed_quiz")
    assert quiz_map.rate_concept(0, 3) == ("again", "missed_quiz")


def test_cli_json_end_to_end_study_then_next_day_quiz(tmp_path):
    import os
    import stat
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    fake_bin = tmp_path / "fake-openclaw"
    fake_bin.write_text(
        """#!/usr/bin/env python3
import json, sys
prompt = sys.argv[sys.argv.index("--prompt") + 1]
payload = json.loads(prompt.split("## Input\\n", 1)[1])
if "slots" in payload:
    qs = []
    for s in payload["slots"]:
        if s["question_type"] == "mcq":
            qs.append({
                "slot": s["slot"], "concept_key": s["concept_key"], "question_type": "mcq",
                "prompt": f"MCQ {s['slot']}?", "choices": ["Right", "Wrong 1", "Wrong 2", "Wrong 3"],
                "correct_index": 0, "explanation": "Because of the principle."
            })
        else:
            qs.append({
                "slot": s["slot"], "concept_key": s["concept_key"], "question_type": "true_false",
                "prompt": f"TF {s['slot']}?", "answer": True, "explanation": "It holds."
            })
    reply = {"questions": qs}
elif "section" in payload:
    reply = {
        "nodes": [{
            "concept_key": "scaling_law",
            "title": "Scaling law",
            "principle": "Dividing dot products by sqrt(d_k) keeps softmax gradients healthy.",
            "examples": [{"title": "Width doubles", "setup": "d_k doubles.", "walkthrough": "Scores grow without scaling."}],
            "visualizations": [{"caption": "Bars", "kind": "ascii", "body": "unscaled | scaled"}],
            "angles": [
                {"label": "mechanism", "body": "Dot product sums d_k terms."},
                {"label": "failure", "body": "Softmax collapses to one token."},
            ],
            "supporting_context": [],
        }],
        "edges": [],
    }
else:
    reply = {"messages": ["Lesson text on scaling."]}
print(json.dumps({"ok": True, "outputs": [{"text": json.dumps(reply)}], "provider": "fake", "model": "fake"}))
"""
    )
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

    home = tmp_path / "home"
    key = "telegram:default:99"

    def run_cli(args, now_iso, stdin_bytes=b""):
        env = {
            **os.environ,
            "PROMETEO_HOME": str(home),
            "PROMETEO_BACKEND": "openclaw-infer",
            "PROMETEO_OPENCLAW_BIN": str(fake_bin),
            "PROMETEO_NOW": now_iso,
        }
        proc = subprocess.run(
            [str(root / ".venv/bin/prometeo"), "--conversation", key, "--json", *args],
            input=stdin_bytes,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr.decode()
        return json.loads(proc.stdout)

    day0 = "2026-09-24T08:00:00+00:00"
    day1 = "2026-09-25T08:00:00+00:00"

    run_cli(["ingest", "-", "--name", "attn.md"], day0, b"# Attention\n\nScaling prevents saturation.\n")
    run_cli(["scope", "whole"], day0)

    bite = run_cli(["today"], day0)
    assert bite["phase"] == "DISCUSSING"
    assert [b["event"] for b in bite["buttons"]] == ["reply", "done"]

    done = run_cli(["done"], day0)
    assert done["phase"] == "BITE_DONE"
    assert "starting tomorrow" in done["messages"][0]

    # Day 1: quiz starts automatically with 3 questions and inline answer buttons
    quiz_start = run_cli(["today"], day1)
    assert quiz_start["phase"] == "QUIZZING"
    assert quiz_start["state"]["focus"]["quiz"]["total"] == 3
    assert '"correct"' not in json.dumps(quiz_start["state"])
    assert all(b["event"] == "answer" for b in quiz_start["buttons"])

    # Answer all 3 questions via CLI `answer -`
    current = quiz_start
    while current["phase"] == "QUIZZING":
        q = current["state"]["focus"]["quiz"]
        choice = "A" if q["question_type"] == "mcq" else "true"
        current = run_cli(["answer", "-"], day1, choice.encode())

    assert current["phase"] == "BITE_DONE"
    assert "Quiz complete:" in current["messages"][0]

