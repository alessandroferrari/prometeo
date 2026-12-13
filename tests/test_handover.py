"""Agent handover: state snapshot, deferred mapping, pipeline fixes. Checks C10, C11b, C14, C16."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from prometeo.conversation import conversation_db, state_path
from prometeo.ingest import parse_markdown
from prometeo.skills import validate_open_coach
from prometeo.store import Store
from test_acceptance import Scripted, _open_messages, _probe_body, _two_node_map, make_runner, node, write_md

ROOT = Path(__file__).resolve().parents[1]


def _bite(payload):
    return _probe_body() if payload["turn"] == "probe" else _open_messages()


def test_c10_deferred_scope_maps_nothing_until_map(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": _bite})
    runner = make_runner(tmp_path, llm)
    runner.ingest(write_md(tmp_path, "src.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n"))
    text = runner.scope("whole", defer_map=True)
    item_id = runner.store.focus()
    assert runner.deferred_job == {"kind": "map", "item_id": item_id, "total": 2}
    assert "in the background" in text
    assert not any(call["skill"] == "cartographer" for call in llm.calls)
    assert runner.store.item(item_id)["phase"] == "SCOPING"
    mapped = runner.map_item(item_id)
    assert "Mapped 2 concepts" in mapped
    assert runner.store.item(item_id)["phase"] == "SYLLABUS_ACTIVE"


def test_c11b_stop_during_mapping_wins(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": _bite})
    runner = make_runner(tmp_path, llm)
    runner.ingest(write_md(tmp_path, "src.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n"))
    runner.scope("whole", defer_map=True)
    item_id = runner.store.focus()
    original = llm.handlers["cartographer"]

    def stop_midway(payload):
        if payload["mode"] == "map" and payload["section"]["section_id"] == "2":
            runner.stop()
        return original(payload)

    llm.handlers["cartographer"] = stop_midway
    text = runner.map_item(item_id)
    assert "was not saved" in text
    assert runner.store.item(item_id)["phase"] == "STOPPED"
    assert runner.store.nodes(item_id) == []
    assert runner.store.conn.execute("SELECT count(*) FROM chunk_outputs").fetchone()[0] == 2


def test_c14_snapshot_has_the_quiz_and_never_its_answers(tmp_path):
    from datetime import timedelta
    from test_acceptance import NOW, _quiz_handler

    llm = Scripted({"cartographer": _two_node_map, "bite": _bite, "quiz": _quiz_handler})
    day = {"now": NOW}
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])
    runner.ingest(write_md(tmp_path, "src.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n"))
    runner.scope("whole")
    runner.today()
    discussing = runner.state_snapshot()
    assert discussing["focus"]["phase"] == "DISCUSSING"
    assert discussing["focus"]["concept"]["concept_key"] == "root_idea"
    assert "done" in discussing["allowed"] and "reply" in discussing["allowed"]
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    # Day 1 opens child_idea learning bite first; done chains into QUIZZING on root_idea
    runner.today()
    assert runner.state_snapshot()["focus"]["phase"] == "DISCUSSING"
    assert runner.state_snapshot()["focus"]["concept"]["concept_key"] == "child_idea"
    runner.done()
    state = runner.state_snapshot()
    assert state["focus"]["phase"] == "QUIZZING"
    assert state["focus"]["quiz"]["current"] == 1
    assert state["focus"]["quiz"]["total"] == 3
    assert "answer" in state["allowed"] and "reply" not in state["allowed"]
    dumped = json.dumps(state)
    assert '"correct"' not in dumped
    assert '"explanation"' not in dumped
    assert "Scaling keeps scores out of softmax saturation." not in dumped
    assert "Direct lookup trades path length 1 for quadratic cost." not in dumped


def test_c14_cli_writes_the_snapshot(tmp_path):
    home = tmp_path / "home"
    env = {**os.environ, "PROMETEO_HOME": str(home)}
    key = "telegram:default:77"
    completed = subprocess.run(
        [str(ROOT / ".venv/bin/prometeo"), "--conversation", key, "--json", "ingest", "-", "--name", "note.md"],
        input=b"# Rivers\n\nA river finds the sea.\n",
        capture_output=True,
        env=env,
        check=False,
    )
    payload = json.loads(completed.stdout)
    assert payload["state"]["focus"]["phase"] == "SCOPING"
    assert "claims" not in payload
    on_disk = json.loads(Path(state_path_for(home, key)).read_text())
    assert on_disk["conversation"] == key
    assert on_disk["focus"]["scope_question"].startswith("1 top-level sections")
    assert on_disk["allowed"]


def state_path_for(home: Path, key: str) -> str:
    previous = os.environ.get("PROMETEO_HOME")
    os.environ["PROMETEO_HOME"] = str(home)
    try:
        return str(state_path(key))
    finally:
        if previous is None:
            del os.environ["PROMETEO_HOME"]
        else:
            os.environ["PROMETEO_HOME"] = previous


def test_progress_lines_carry_counts(capsys):
    from argparse import Namespace

    from prometeo.cli import _progress

    report = _progress(Namespace(json=True))
    report("Mapping started. 78 parts.")
    report("Mapped 12 of 78.")
    report("Building the concept graph.")
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert lines[0] == {"progress": "Mapping started. 78 parts.", "done": 0, "total": 78}
    assert lines[1] == {"progress": "Mapped 12 of 78.", "done": 12, "total": 78}
    assert lines[2] == {"progress": "Building the concept graph."}


def test_p1_open_may_not_name_a_command():
    with pytest.raises(ValueError, match="command"):
        validate_open_coach({"messages": ["When ready, send /prometeo_test."]})


def test_p2_numbered_headings_split_a_long_single_section():
    filler = "Body text of the section, long enough to matter. " * 80
    text = "\n".join([
        "Alpamayo-R1: Bridging Reasoning and Action",
        filler,
        "1. Introduction",
        filler,
        "1. WedevelopastructuredChainofCausationlabelingframeworkthatproducesdecision-grounded,",
        "2. Related Work",
        filler,
        "2.1. VLMs and VLAs in Autonomous Driving",
        filler,
        "5. Organize Cause and Effect into CoC",
        "3. Building a Reasoning VLA Architecture",
        filler,
        "3.1. VLM Backbone",
        filler,
        "3.1.1. VisionEncoding",
        filler,
        "5 Behavior and causal reasoning fully consistent.",
        "4. Conclusion",
        filler,
    ])
    assert len(text) > 30_000
    bundle = parse_markdown(text, "alpamayo r1")
    ids = [section.section_id for section in bundle.sections]
    assert ids == ["0", "1", "2", "2.1", "3", "3.1", "3.1.1", "4"]
    assert bundle.title == "alpamayo r1"
    by_id = {section.section_id: section for section in bundle.sections}
    assert by_id["3.1.1"].parent_id == "3.1"
    assert by_id["3.1.1"].level == 3
    assert "5. Organize Cause" in by_id["2.1"].text


def test_p2_short_or_unnumbered_documents_are_unchanged():
    short = parse_markdown("1. Intro\n\ntext\n\n2. More\n\ntext\n\n3. End\n\ntext\n", "note")
    assert [section.section_id for section in short.sections] == ["0"]
    prose = parse_markdown("plain words. " * 4000, "note")
    assert [section.section_id for section in prose.sections] == ["0"]


def test_p3_scope_question_states_calls_and_time(tmp_path):
    llm = Scripted({"cartographer": _two_node_map, "bite": _bite})
    runner = make_runner(tmp_path, llm)
    for elapsed in (50_000, 60_000, 70_000):
        runner.store.insert_model_call({
            "at": "2026-09-24T08:00:00+00:00", "skill": "cartographer", "backend": "openclaw-infer",
            "prompt_bytes": 1, "elapsed_ms": elapsed, "ok": True,
        })
    text = runner.ingest(write_md(tmp_path, "one.md", "just text with no heading\n\n" + "para. " * 2000))
    assert "no outline" in text
    assert "The whole document is 3 mapping calls, about 3 minutes." in text
    assert "2 mapping calls, about 2 minutes" in runner.ingest(write_md(tmp_path, "two.md", "# A\n\na\n\n# B\n\nb\n"))


def test_p4_flat_graph_diagnoses_in_document_order(tmp_path):
    def five(payload):
        if payload["mode"] == "repair":
            return {"nodes": [], "edges": []}
        sid = payload["section"]["section_id"]
        keys = {"1": "zeta_first", "2": "beta_second", "3": "gamma_third", "4": "alpha_fourth", "5": "alpha_fifth"}
        edges = [{"src": "alpha_fourth", "dst": "alpha_fifth", "relation": "depends_on"}] if sid == "5" else []
        return {
            "nodes": [node(concept_key=keys[sid], title=keys[sid], principle=f"Idea {sid} holds because of reason {sid}.")],
            "edges": edges,
        }

    llm = Scripted({"cartographer": five, "bite": _bite})
    runner = make_runner(tmp_path, llm)
    body = "".join(f"# S{i}\n\ntext {i}\n\n" for i in range(1, 6))
    runner.ingest(write_md(tmp_path, "flat.md", body))
    runner.scope("whole")
    item = runner.store.item(runner.store.focus())
    assert item["diagnostic_queue"] == ["zeta_first", "beta_second", "gamma_third"]
