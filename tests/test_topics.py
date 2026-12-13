"""Multi-source topic architecture, incremental mapping, cross-source linking, and migration tests."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from prometeo import graph
from prometeo.graph import ChunkOutput, Edge, Node
from prometeo.ingest import convert_to_markdown
from prometeo.runner import Runner
from prometeo.store import Store
from test_acceptance import NOW, Scripted, _open_messages, _quiz_handler, make_runner, node, write_md

ROOT = Path(__file__).resolve().parents[1]


def _multi_cartographer(payload):
    mode = payload["mode"]
    if mode == "link":
        keys = {c["concept_key"] for c in payload["concepts"]}
        edges = []
        if {"scaled_attention", "flash_attention"}.issubset(keys):
            edges.append({"src": "scaled_attention", "dst": "flash_attention", "relation": "depends_on"})
        return {"edges": edges}
    if mode == "repair":
        return {"nodes": [], "edges": []}
    label = payload["section"]["label"].lower()
    if "io awareness" in label or "flash" in label:
        return {
            "nodes": [
                node(
                    concept_key="flash_attention",
                    title="FlashAttention IO-awareness",
                    principle="Tiling attention in SRAM avoids materializing the quadratic score matrix in HBM.",
                )
            ],
            "edges": [],
        }
    if "scaled" in label or "attention" in label:
        return {
            "nodes": [
                node(
                    concept_key="scaled_attention",
                    title="Scaled dot-product attention",
                    principle="Dividing dot products by sqrt(d_k) prevents softmax saturation as width grows.",
                )
            ],
            "edges": [],
        }
    if "shared" in label or "softmax" in label:
        return {
            "nodes": [
                node(
                    concept_key="softmax_stability",
                    title="Softmax stability",
                    principle="Large logits drive softmax into saturated gradients unless normalized or scaled.",
                )
            ],
            "edges": [],
        }
    return {"nodes": [], "edges": []}


def test_create_topic_add_multiple_sources_and_reverse_order_linking(tmp_path):
    """Adding FlashAttention BEFORE Attention Is All You Need still orders scaled_attention first via mode: link."""
    llm = Scripted({"cartographer": _multi_cartographer, "bite": lambda _p: _open_messages()})
    runner = make_runner(tmp_path, llm)

    created = runner.create_topic("Efficient Transformers")
    assert "Created topic" in created
    topic_id = runner.store.focus()
    assert topic_id == "efficient_transformers"
    assert runner.store.item(topic_id)["phase"] == "SCOPING"
    assert "no sources yet" in runner.scope("whole").lower()

    # Upload FlashAttention FIRST, Attention SECOND
    p1 = write_md(tmp_path, "flash.md", "# FlashAttention\n\n## IO Awareness\n\nSRAM tiling beats HBM.\n")
    p2 = write_md(tmp_path, "attn.md", "# Attention Is All You Need\n\n## Scaled Attention\n\nDivide by sqrt(d_k).\n")
    r1 = runner.add_source(p1)
    assert "[s1] FlashAttention" in r1
    r2 = runner.add_source(p2)
    assert "[s2] Attention Is All You Need" in r2
    assert "2 sources in this topic" in r2
    assert "Whole topic" in r2

    listed = runner.sources()
    assert "[s1] FlashAttention" in listed
    assert "[s2] Attention Is All You Need" in listed

    mapped = runner.scope("whole")
    assert "Mapped 2 concepts across 2 sources" in mapped
    assert runner.store.item(topic_id)["phase"] == "SYLLABUS_ACTIVE"

    link_calls = [c for c in llm.calls if c["skill"] == "cartographer" and c["payload"]["mode"] == "link"]
    assert len(link_calls) == 1
    assert {"src": "scaled_attention", "dst": "flash_attention", "relation": "depends_on"} in runner.store.edges(topic_id)

    # Diagnostic/new syllabus puts scaled_attention BEFORE flash_attention despite reverse upload order!
    runner.today()
    assert runner.store.pending(topic_id)["concept_key"] == "scaled_attention"


def test_multi_source_qualified_scope_and_llm_scope(tmp_path):
    def resolve_scope(payload):
        assert all("source_id" in entry and "source_title" in entry for entry in payload["outline"])
        return {"selections": [{"source_id": "s1", "section_ids": ["2"]}, {"source_id": "s2", "section_ids": ["1"]}]}

    llm = Scripted({"scope": resolve_scope, "cartographer": _multi_cartographer})
    runner = make_runner(tmp_path, llm)
    runner.create_topic("Transformers")
    runner.add_source(write_md(tmp_path, "a.md", "# Intro\n\nx\n\n# Scaled Attention\n\ny\n"))
    runner.add_source(write_md(tmp_path, "b.md", "# IO Awareness\n\nz\n\n# Appendix\n\nw\n"))

    # Pure-Python qualified scoping (no LLM call)
    draft = runner.scope("s1:2 s2:1")
    assert "[s1]" in draft and "2 Scaled Attention" in draft
    assert "[s2]" in draft and "1 IO Awareness" in draft
    assert llm.calls == []

    # Change clears draft, then LLM description resolves across both sources
    runner.scope("change")
    desc_draft = runner.scope("scaled attention from first and io awareness from second")
    assert "2 Scaled Attention" in desc_draft and "1 IO Awareness" in desc_draft
    assert len([c for c in llm.calls if c["skill"] == "scope"]) == 1

    mapped = runner.scope("yes")
    assert "Mapped 2 concepts across 2 sources" in mapped


def test_incremental_add_reuses_chunk_cache_and_coalesces_concepts(tmp_path):
    llm = Scripted({"cartographer": _multi_cartographer, "bite": lambda _p: _open_messages()})
    runner = make_runner(tmp_path, llm)

    # Start with single-source ingest, scope & map it
    p1 = write_md(tmp_path, "paper1.md", "# Attention\n\n## Softmax\n\nSoftmax saturates on large logits.\n")
    runner.ingest(p1)
    topic_id = runner.store.focus()
    runner.scope("whole")
    first_map_calls = [c for c in llm.calls if c["skill"] == "cartographer" and c["payload"]["mode"] == "map"]
    assert len(first_map_calls) == 2

    # Now add a second PDF that also discusses Softmax + FlashAttention
    p2 = write_md(
        tmp_path,
        "paper2.md",
        "# FlashAttention\n\n## Shared Softmax\n\nOnline softmax rescales blocks.\n\n## IO Awareness\n\nSRAM tiling.\n",
    )
    add_reply = runner.add_source(p2)
    assert "New source [s2] FlashAttention" in add_reply
    assert "Previously mapped sources stay cached" in add_reply
    assert runner.store.item(topic_id)["phase"] == "SCOPING"

    llm.calls.clear()
    mapped = runner.scope("whole")
    assert "across 2 sources" in mapped
    map_calls_after = [c for c in llm.calls if c["skill"] == "cartographer" and c["payload"]["mode"] == "map"]
    # ONLY paper2's 3 sections were sent to Cartographer; paper1's 2 sections came from chunk_outputs cache!
    assert len(map_calls_after) == 3
    assert all(c["payload"]["section"]["source_id"] == "s2" for c in map_calls_after)

    # Shared concept has spans from BOTH s1 and s2
    nodes_by_key = {n["concept_key"]: n for n in runner.store.nodes(topic_id)}
    assert "softmax_stability" in nodes_by_key
    span_sources = {s["source_id"] for s in nodes_by_key["softmax_stability"]["source_spans"]}
    assert span_sources == {"s1", "s2"}


def test_multi_source_excerpts_in_bite_and_quiz(tmp_path):
    bite_payloads = []
    quiz_payloads = []

    def bite_handler(payload):
        bite_payloads.append(payload)
        return _open_messages()

    def quiz_handler(payload):
        quiz_payloads.append(payload)
        return _quiz_handler(payload)

    day = {"now": NOW}
    llm = Scripted({"cartographer": _multi_cartographer, "bite": bite_handler, "quiz": quiz_handler})
    runner = make_runner(tmp_path, llm, now=lambda: day["now"])

    runner.create_topic("Softmax Deep Dive")
    runner.add_source(write_md(tmp_path, "p1.md", "# Paper One\n\n## Softmax\n\nPaper one explains logit scaling.\n"))
    runner.add_source(write_md(tmp_path, "p2.md", "# Paper Two\n\n## Shared Softmax\n\nPaper two explains online rescaling.\n"))
    runner.scope("whole")

    # Open bite on the coalesced concept
    runner.today()
    assert len(bite_payloads) == 1
    excerpts = bite_payloads[0].get("source_excerpts")
    assert excerpts is not None and len(excerpts) == 2
    assert {e["source_id"] for e in excerpts} == {"s1", "s2"}
    assert "logit scaling" in excerpts[0]["text"]
    assert "online rescaling" in excerpts[1]["text"]

    # Finish bite on Day 0, quiz on Day 1
    runner.done()
    day["now"] = NOW + timedelta(days=1)
    runner.today()
    assert len(quiz_payloads) == 1
    c_payload = quiz_payloads[0]["concepts"]["softmax_stability"]
    assert len(c_payload["source_excerpts"]) == 2


def test_add_source_mid_bite_stages_without_disrupting_pending(tmp_path):
    llm = Scripted({"cartographer": _multi_cartographer, "bite": lambda _p: _open_messages()})
    runner = make_runner(tmp_path, llm)

    runner.ingest(write_md(tmp_path, "p1.md", "# Attention\n\n## Scaled Attention\n\nBody.\n"))
    topic_id = runner.store.focus()
    runner.scope("whole")
    runner.today()
    assert runner.store.item(topic_id)["phase"] == "DISCUSSING"
    pending_before = runner.store.pending(topic_id)

    # Add a second source mid-discussion
    msg = runner.add_source(write_md(tmp_path, "p2.md", "# Flash\n\n## IO Awareness\n\nSRAM.\n"))
    assert "Finish or park the current bite" in msg
    assert runner.store.item(topic_id)["phase"] == "DISCUSSING"
    assert runner.store.pending(topic_id) == pending_before

    # Finish bite, then run scope to map the staged source
    runner.done()
    assert runner.store.item(topic_id)["phase"] == "BITE_DONE"
    mapped = runner.scope("whole")
    assert "across 2 sources" in mapped
    assert {n["concept_key"] for n in runner.store.nodes(topic_id)} == {"scaled_attention", "flash_attention"}


def test_remove_source_keeps_shared_concepts_and_global_cards(tmp_path):
    llm = Scripted({"cartographer": _multi_cartographer, "bite": lambda _p: _open_messages()})
    runner = make_runner(tmp_path, llm)

    runner.create_topic("Attention Study")
    runner.add_source(
        write_md(
            tmp_path,
            "p1.md",
            "# Paper One\n\n## Scaled Attention\n\nScale.\n\n## Softmax\n\nShared idea.\n",
        )
    )
    runner.add_source(
        write_md(
            tmp_path,
            "p2.md",
            "# Paper Two\n\n## Shared Softmax\n\nShared idea again.\n\n## IO Awareness\n\nTiling.\n",
        )
    )
    runner.scope("whole")
    topic_id = runner.store.focus()

    # Study scaled_attention so it gets a card in global matrix
    runner.today()
    runner.done()
    assert runner.store.card("scaled_attention")["card_json"] is not None

    # Remove s1: scaled_attention (s1-only) leaves DAG; softmax_stability (s1+s2) and flash_attention (s2) stay!
    reply = runner.remove_source("s1")
    assert "Removed [s1]" in reply
    assert "Dropped 1 concepts" in reply
    remaining_keys = {n["concept_key"] for n in runner.store.nodes(topic_id)}
    assert remaining_keys == {"softmax_stability", "flash_attention"}
    # Remaining span on softmax_stability is s2 only
    sm = next(n for n in runner.store.nodes(topic_id) if n["concept_key"] == "softmax_stability")
    assert [sp["source_id"] for sp in sm["source_spans"]] == ["s2"]
    # Global card for scaled_attention is preserved!
    assert runner.store.card("scaled_attention")["card_json"] is not None


def test_duplicate_hash_blocked_within_topic_allowed_across_topics(tmp_path):
    llm = Scripted({"cartographer": _multi_cartographer})
    runner = make_runner(tmp_path, llm)
    paper = write_md(tmp_path, "attn.md", "# Attention\n\n## Scaled Attention\n\nBody.\n")

    runner.create_topic("Topic A")
    runner.add_source(paper)
    dup = runner.add_source(paper)
    assert "already in topic_a as s1" in dup

    runner.create_topic("Topic B")
    ok = runner.add_source(paper)
    assert "[s1] Attention" in ok


def test_link_cycle_breaking_prefers_dropping_link_edge_over_chunk_edge():
    nodes = [
        Node("alpha", "Alpha", "Principle Alpha.", [{"source_id": "s1", "section_id": "1", "label": "One", "chunk": 0}]),
        Node("beta", "Beta", "Principle Beta.", [{"source_id": "s1", "section_id": "2", "label": "Two", "chunk": 0}]),
    ]
    chunk_edges = [Edge("alpha", "beta", origin="chunk")]
    order = {("s1", "1"): (0, 0), ("s1", "2"): (0, 1)}
    # Link pass proposes reverse edge beta -> alpha, creating a cycle with chunk edge alpha -> beta
    merged, drops = graph.merge_link_edges(
        nodes, chunk_edges, [{"src": "beta", "dst": "alpha", "relation": "depends_on"}], order
    )
    assert drops == [("beta", "alpha")]
    assert [(e.src, e.dst) for e in merged] == [("alpha", "beta")]


def test_link_pass_failure_degrades_gracefully(tmp_path):
    def flaky_cartographer(payload):
        if payload["mode"] == "link":
            raise RuntimeError("link backend hiccup")
        return _multi_cartographer(payload)

    llm = Scripted({"cartographer": flaky_cartographer})
    runner = make_runner(tmp_path, llm)
    runner.create_topic("Resilient Topic")
    runner.add_source(write_md(tmp_path, "p1.md", "# A\n\n## Scaled Attention\n\nOne.\n"))
    runner.add_source(write_md(tmp_path, "p2.md", "# B\n\n## IO Awareness\n\nTwo.\n"))
    mapped = runner.scope("whole")
    assert "Mapped 2 concepts across 2 sources" in mapped
    assert runner.store.item(runner.store.focus())["phase"] == "SYLLABUS_ACTIVE"


def test_legacy_single_source_sqlite_migrates_cleanly(tmp_path):
    """An old single-source DB (items.content_hash UNIQUE, no sources table, no source_id) upgrades cleanly."""
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE settings (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          timezone TEXT NOT NULL,
          day_rollover_hour INTEGER NOT NULL,
          desired_retention REAL NOT NULL,
          enable_fuzzing INTEGER NOT NULL,
          judge_samples INTEGER NOT NULL,
          judge_temperature REAL NOT NULL,
          quote_match_threshold REAL NOT NULL
        );
        INSERT INTO settings VALUES (1, 'UTC', 4, 0.9, 0, 1, 0.7, 90);
        CREATE TABLE items (
          item_id TEXT PRIMARY KEY,
          title TEXT NOT NULL,
          content_hash TEXT NOT NULL UNIQUE,
          phase TEXT NOT NULL,
          scope_json TEXT,
          scope_draft_json TEXT,
          hidden_until TEXT,
          day_closed_until TEXT,
          diagnostic_queue_json TEXT
        );
        INSERT INTO items VALUES (
          'attn', 'Attention', 'abc123', 'SYLLABUS_ACTIVE',
          '{"mode":"whole","section_ids":["1"],"query":""}', NULL, NULL, NULL, '["scaled_attention"]'
        );
        CREATE TABLE sections (
          item_id TEXT NOT NULL,
          section_id TEXT NOT NULL,
          parent_id TEXT,
          level INTEGER NOT NULL,
          section_order INTEGER NOT NULL,
          label TEXT NOT NULL,
          text TEXT NOT NULL,
          PRIMARY KEY (item_id, section_id)
        );
        INSERT INTO sections VALUES ('attn', '1', NULL, 1, 0, 'Scaled Attention', 'Divide by sqrt(d_k).');
        CREATE TABLE chunk_outputs (
          item_id TEXT NOT NULL,
          section_id TEXT NOT NULL,
          chunk INTEGER NOT NULL,
          text_hash TEXT NOT NULL,
          output_json TEXT NOT NULL,
          PRIMARY KEY (item_id, section_id, chunk, text_hash)
        );
        CREATE TABLE nodes (
          item_id TEXT NOT NULL,
          concept_key TEXT NOT NULL,
          title TEXT NOT NULL,
          principle TEXT NOT NULL,
          source_spans_json TEXT NOT NULL,
          supporting_context_json TEXT NOT NULL,
          examples_json TEXT NOT NULL,
          visualizations_json TEXT NOT NULL,
          angles_json TEXT NOT NULL,
          material_gaps_json TEXT NOT NULL,
          PRIMARY KEY (item_id, concept_key)
        );
        INSERT INTO nodes VALUES (
          'attn', 'scaled_attention', 'Scaled attention', 'Divide by sqrt(d_k).',
          '[{"section_id":"1","label":"Scaled Attention","chunk":0}]',
          '[]', '[]', '[]', '[]', '[]'
        );
        CREATE TABLE focus (id INTEGER PRIMARY KEY CHECK (id = 1), focused_item_id TEXT);
        INSERT INTO focus VALUES (1, 'attn');
        """
    )
    conn.commit()
    conn.close()

    store = Store(str(db_path))
    try:
        srcs = store.sources("attn")
        assert len(srcs) == 1
        assert srcs[0]["source_id"] == "s1"
        assert srcs[0]["scope"]["mode"] == "whole"
        secs = store.sections("attn")
        assert secs[0]["source_id"] == "s1"
        spans = store.nodes("attn")[0]["source_spans"]
        assert spans[0]["source_id"] == "s1"
        assert spans[0]["source_title"] == "Attention"

        # Can immediately add a 2nd source and create an empty topic (content_hash=None) on migrated DB!
        runner = Runner(store, Scripted({"cartographer": _multi_cartographer}), now=lambda: NOW)
        added = runner.add_source(write_md(tmp_path, "flash.md", "# Flash\n\n## IO Awareness\n\nSRAM.\n"))
        assert "[s2] Flash" in added
        created = runner.create_topic("Empty Topic")
        assert "Created topic" in created
    finally:
        store.close()


def test_python_pdf2md_conversion(tmp_path, monkeypatch):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\nfake pdf bytes")

    # Without PROMETEO_PDF2MD, fails cleanly
    monkeypatch.delenv("PROMETEO_PDF2MD", raising=False)
    with pytest.raises(RuntimeError, match="PROMETEO_PDF2MD"):
        convert_to_markdown(str(pdf))

    # With PROMETEO_PDF2MD, converts to markdown and ingests cleanly
    converter = tmp_path / "fake_pdf2md.py"
    converter.write_text(
        "import sys, pathlib\n"
        "pathlib.Path(sys.argv[2]).write_text('# Converted PDF\\n\\n## Core Idea\\n\\nBody text.\\n')\n"
    )
    monkeypatch.setenv("PROMETEO_PDF2MD", f"{sys.executable} {converter} {{in}} {{out}}")

    runner = make_runner(tmp_path, Scripted({}))
    reply = runner.ingest(str(pdf))
    assert "Converted PDF" in reply
    assert "Core Idea" in reply


def test_cli_topic_workflow_json(tmp_path):
    home = tmp_path / "home"
    env = {**os.environ, "PROMETEO_HOME": str(home)}
    key = "telegram:default:99"
    bin_path = str(ROOT / ".venv/bin/prometeo")

    def run_cli(*args, stdin_bytes=b""):
        proc = subprocess.run(
            [bin_path, "--conversation", key, "--json", *args],
            input=stdin_bytes,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr.decode()
        return json.loads(proc.stdout)

    r_new = run_cli("topic", "new", "RLHF Study")
    assert r_new["ok"] is True
    assert r_new["item_id"] == "rlhf_study"
    assert r_new["buttons"] == []
    assert r_new["state"]["focus"]["sources"] == []

    p1 = write_md(tmp_path, "p1.md", "# PPO\n\n## Clipped Objective\n\nClip ratios.\n")
    p2 = write_md(tmp_path, "p2.md", "# DPO\n\n## Direct Preference\n\nNo reward model.\n")

    r_add1 = run_cli("add", p1)
    assert len(r_add1["state"]["focus"]["sources"]) == 1
    assert any(b["label"] == "Whole document" for b in r_add1["buttons"])

    r_add2 = run_cli("add", p2)
    assert len(r_add2["state"]["focus"]["sources"]) == 2
    assert any(b["label"] == "Whole topic" for b in r_add2["buttons"])

    r_srcs = run_cli("sources")
    assert "[s1] PPO" in r_srcs["messages"][0]
    assert "[s2] DPO" in r_srcs["messages"][0]

    r_rm = run_cli("remove-source", "s2")
    assert "Removed [s2]" in r_rm["messages"][0]
    assert len(r_rm["state"]["focus"]["sources"]) == 1
