"""Tests for /prometeo_bites, /prometeo_refresh, and /prometeo_check_my_understanding."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fsrs import Card

from prometeo.cli import main as cli_main
from prometeo.jsonout import buttons_for, hint_for
from prometeo.runner import Runner
from prometeo.skills import validate_check_understanding
from prometeo.store import SCHEMA, Store
from prometeo.textutil import FORK_LINE, brief_description, extract_key_terms
from test_acceptance import NOW, Scripted, node, write_md


def _tech_map():
    def handler(payload):
        if payload["mode"] == "repair":
            return {"nodes": [], "edges": []}
        sid = int(payload["section"]["section_id"])
        if sid == 1:
            return {
                "nodes": [
                    node(
                        concept_key="lora_adapters",
                        title="LoRA Low-Rank Adaptation",
                        principle="LoRA freezes pre-trained weights and trains low-rank adapter matrices A and B to cut fine-tuning memory.",
                        supporting_context=[
                            "Rank r controls parameter budget vs expressivity.",
                            "Merged into base weights at inference with zero added latency.",
                        ],
                    )
                ],
                "edges": [],
            }
        return {
            "nodes": [
                node(
                    concept_key="kv_cache_memory",
                    title="KV-Cache Autoregressive Reuse",
                    principle="Caching Key and Value tensors across decoding steps avoids quadratic recomputation at the cost of VRAM bandwidth.",
                    supporting_context=[
                        "GQA and MQA shrink KV-cache footprint.",
                        "PagedAttention reduces KV fragmentation.",
                    ],
                )
            ],
            "edges": [],
        }

    return handler


def _bite_llm(payload):
    key = payload["concept"]["concept_key"]
    turn = payload["turn"]
    if turn == "open":
        return {
            "messages": [
                f"Opening lesson for {key}: uses `LoRA` / `KV-cache` mechanism clearly.",
                f"Second paragraph illustrating {key} tradeoff.",
            ],
            "image": {"needed": False},
        }
    return {
        "messages": [f"Coaching follow-up on {key}: here is a deeper explanation."],
        "image": {"needed": False},
    }


def _check_llm(payload):
    return {
        "verdict": "mostly_correct",
        "what_is_right": [
            "Accurately explained freezing base weights and training smaller matrices.",
        ],
        "concept_feedback": [
            "Clarify that rank r bounds the subspace of weight updates, not the input dimension.",
        ],
        "terminology_feedback": [
            "You called them 'two tiny side tables' — the standard term is low-rank adapter matrices (LoRA).",
        ],
        "important_omissions": [
            "Adapters can be merged back into the frozen weights at inference for zero latency overhead.",
        ],
        "summary": "Strong grasp of the core memory-saving idea; remember rank r and zero-overhead inference merging.",
    }


def _make_runner(tmp_path, llm, clock, image_gen=None) -> Runner:
    store = Store(str(tmp_path / "p.sqlite"))
    store.update_settings(enable_fuzzing=False, timezone="UTC", day_rollover_hour=4)
    return Runner(store, llm, now=lambda: clock["now"], image_gen=image_gen)


def _enroll_two(tmp_path, runner) -> str:
    md = "# Section 1\n\nLoRA details.\n\n# Section 2\n\nKV-cache details."
    path = write_md(tmp_path, "llm_notes.md", md)
    runner.ingest(path)
    runner.scope("whole")
    return runner.store.focus()


def test_bites_lists_delivered_subtopics_chronologically_without_mutating_state(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _tech_map(), "bite": _bite_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_two(tmp_path, runner)

    empty = runner.bites()
    assert "No learning bites have been delivered" in empty

    # Deliver first bite -> recorded as b1 immediately on open
    runner.today()
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    mid_list = runner.bites()
    assert "[b1] LoRA Low-Rank Adaptation" in mid_list
    assert "low-rank adapter matrices" in mid_list
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"

    # Complete first bite and open second bite -> b2
    runner.done()
    runner.another()
    both = runner.bites()
    assert "Learning bites (2):" in both
    assert "[b1] LoRA Low-Rank Adaptation" in both
    assert "[b2] KV-Cache Autoregressive Reuse" in both
    assert both.index("[b1]") < both.index("[b2]")

    # Lookup works by b1, B1, bare 1, [b1], and concept_key
    for ref in ("b1", "B1", "1", "[b1]", "lora_adapters"):
        resolved = runner.store.resolve_delivered_bite(item_id, ref)
        assert resolved is not None
        assert resolved["sub_id"] == "b1"
        assert resolved["concept_key"] == "lora_adapters"


def test_refresh_recalls_saved_bite_without_llm_and_preserves_fsrs_due(tmp_path):
    clock = {"now": NOW}
    img_file = tmp_path / "diag.png"
    img_file.write_bytes(b"fake-png")

    def fake_image_gen(prompt, caption):
        return {"path": str(img_file), "mime_type": "image/png", "caption": caption}

    def bite_with_img(payload):
        if payload["turn"] == "open":
            return {
                "messages": ["Stored LoRA bite paragraph."],
                "image": {"needed": True, "prompt": "LoRA diagram", "caption": "LoRA matrices"},
            }
        return {"messages": ["Coached answer."], "image": {"needed": False}}

    llm = Scripted({"cartographer": _tech_map(), "bite": bite_with_img})
    runner = _make_runner(tmp_path, llm, clock, image_gen=fake_image_gen)
    item_id = _enroll_two(tmp_path, runner)

    runner.today()
    runner.done()

    # Simulate an established FSRS card due 10 days in the future
    future_due = NOW + timedelta(days=10)
    card_row = runner.store.card("lora_adapters")
    fsrs_card = Card.from_json(card_row["card_json"])
    fsrs_card.due = future_due
    card_row["card_json"] = fsrs_card.to_json()
    runner.store.save_card(card_row)

    calls_before = len(llm.calls)
    refreshed = runner.refresh("b1")
    assert len(llm.calls) == calls_before  # zero LLM calls!
    assert "[b1] LoRA Low-Rank Adaptation" in refreshed
    assert "Stored LoRA bite paragraph." in refreshed
    assert FORK_LINE in refreshed
    assert runner.store.item(item_id)["phase"] == "DISCUSSING"
    assert runner.store.pending(item_id)["kind"] == "refresh"
    assert len(runner.last_media) == 1
    assert runner.last_media[0]["path"] == str(img_file)

    # Coaching works on refreshed bite
    coached = runner.reply("How does rank r affect memory?")
    assert "Coached answer." in coached
    assert len(llm.calls) == calls_before + 1

    # Finishing a refresh preserves the 10-day FSRS due date
    done_out = runner.done()
    assert 'Done refreshing "LoRA Low-Rank Adaptation".' in done_out
    assert runner.store.item(item_id)["phase"] == "BITE_DONE"
    after_card = Card.from_json(runner.store.card("lora_adapters")["card_json"])
    assert after_card.due == future_due


def test_refresh_refuses_unfinished_new_bite_and_handles_missing_arg(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _tech_map(), "bite": _bite_llm})
    runner = _make_runner(tmp_path, llm, clock)
    _enroll_two(tmp_path, runner)

    runner.today()
    refused = runner.refresh("b1")
    assert "Finish this bite with done" in refused

    runner.done()
    missing = runner.refresh("")
    assert "Specify a sub-id to refresh" in missing
    assert "[b1] LoRA Low-Rank Adaptation" in missing

    unknown = runner.refresh("b99")
    assert "No learning bite 'b99'" in unknown


def test_migration_backfills_legacy_studied_bites_and_refresh_caches_fallback(tmp_path):
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA)
    # Remove delivered_bites rows (simulating upgrade from older DB with studied card)
    conn.execute(
        "INSERT INTO settings (id, timezone, day_rollover_hour, desired_retention, enable_fuzzing, judge_samples, judge_temperature, quote_match_threshold) "
        "VALUES (1, 'UTC', 4, 0.9, 0, 1, 0.7, 90)"
    )
    conn.execute("INSERT INTO focus (id, focused_item_id) VALUES (1, 'topic1')")
    conn.execute(
        "INSERT INTO items (item_id, title, content_hash, phase) VALUES ('topic1', 'Topic 1', NULL, 'SYLLABUS_ACTIVE')"
    )
    conn.execute(
        "INSERT INTO nodes (item_id, concept_key, title, principle, source_spans_json, supporting_context_json, examples_json, visualizations_json, angles_json, material_gaps_json) "
        "VALUES ('topic1', 'lora_adapters', 'LoRA Low-Rank Adaptation', 'Freezes base weights and trains low-rank matrices.', '[]', '[]', '[]', '[]', '[]', '[]')"
    )
    card_json = Card(due=NOW + timedelta(days=2)).to_json()
    conn.execute(
        "INSERT INTO cards (concept_key, title, principle, card_json, mastery_probability, last_rating, last_probe_type, seen_in_json) "
        "VALUES ('lora_adapters', 'LoRA Low-Rank Adaptation', 'Freezes base weights.', ?, 0.9, 'good', 'mcq', '[\"topic1\"]')",
        (card_json,),
    )
    conn.commit()
    conn.close()

    store = Store(str(db_path))
    backfilled = store.delivered_bites("topic1")
    assert len(backfilled) == 1
    assert backfilled[0]["sub_id"] == "b1"
    assert backfilled[0]["messages"] == []

    llm = Scripted({"bite": _bite_llm})
    runner = Runner(store, llm, now=lambda: NOW)
    # First refresh calls Skill 5 once and caches messages
    out1 = runner.refresh("b1")
    assert "Opening lesson for lora_adapters" in out1
    assert len(llm.calls) == 1
    cached = store.delivered_bite("topic1", "b1")
    assert len(cached["messages"]) == 2

    # Second refresh uses cached messages with 0 LLM calls
    runner.done()
    out2 = runner.refresh("b1")
    assert "Opening lesson for lora_adapters" in out2
    assert len(llm.calls) == 1


def test_check_understanding_two_step_and_one_step_with_stt_glossary(tmp_path):
    clock = {"now": NOW}
    llm = Scripted({"cartographer": _tech_map(), "bite": _bite_llm, "check_understanding": _check_llm})
    runner = _make_runner(tmp_path, llm, clock)
    item_id = _enroll_two(tmp_path, runner)

    runner.today()
    # Even during DISCUSSING, state_snapshot carries key_terms for voice clarifications
    disc_snap = runner.state_snapshot()
    assert disc_snap["focus"]["concept"]["sub_id"] == "b1"
    assert "LoRA" in disc_snap["focus"]["concept"]["key_terms"]
    runner.done()

    card_before = runner.store.card("lora_adapters")["card_json"]

    # Step 1: start understanding check
    prompt = runner.check_understanding("b1")
    assert "Understanding check · [b1] LoRA Low-Rank Adaptation" in prompt
    assert "voice message" in prompt
    assert runner.store.item(item_id)["phase"] == "CHECKING"
    assert runner.free_text_event() == "check_answer"

    # today() resends the open check prompt
    assert "Understanding check · [b1]" in runner.today()

    # state_snapshot includes rich STT glossary
    snap = runner.state_snapshot()
    assert snap["focus"]["phase"] == "CHECKING"
    assert snap["focus"]["check"]["sub_id"] == "b1"
    assert "LoRA" in snap["focus"]["check"]["key_terms"]
    assert snap["focus"]["check"]["supporting_context"]
    assert "check_answer" in snap["allowed"]

    # Buttons in CHECKING offer Refresh b1 + Cancel
    chk_buttons = buttons_for(runner.store, "check")
    assert [b["event"] for b in chk_buttons] == ["refresh", "done"]
    assert chk_buttons[0]["arg"] == "b1"

    # Step 2: submit transcribed voice explanation
    feedback = runner.check_answer("Laura freezes the main model and trains two tiny side tables to save memory")
    assert "Understanding check · [b1] LoRA Low-Rank Adaptation — Mostly correct" in feedback
    assert "What you got right:" in feedback
    assert "Concept feedback:" in feedback
    assert "Terminology:" in feedback
    assert "Important omissions:" in feedback
    assert "zero latency overhead" in feedback
    assert runner.store.item(item_id)["phase"] == "BITE_DONE"

    # Check is persisted, and FSRS card is untouched
    checks = runner.store.understanding_checks_for(item_id, "lora_adapters")
    assert len(checks) == 1
    assert checks[0]["sub_id"] == "b1"
    assert checks[0]["evaluation"]["verdict"] == "mostly_correct"
    assert runner.store.card("lora_adapters")["card_json"] == card_before

    # Post-check buttons offer Refresh b1 & Check b1 again
    done_buttons = buttons_for(runner.store, "check-answer")
    events = [(b["event"], b.get("arg")) for b in done_buttons]
    assert ("refresh", "b1") in events
    assert ("check", "b1") in events

    # Done cancels an open check cleanly
    runner.check_understanding("b1")
    assert runner.store.item(item_id)["phase"] == "CHECKING"
    cancelled = runner.done()
    assert "Closed the understanding check." in cancelled
    assert runner.store.item(item_id)["phase"] == "SYLLABUS_ACTIVE"

    # One-step inline check evaluates immediately
    inline_feedback = runner.check_understanding("b1", text="LoRA decomposes weight updates into low-rank matrices.")
    assert "Mostly correct" in inline_feedback
    assert len(runner.store.understanding_checks_for(item_id, "lora_adapters")) == 2


def test_extract_key_terms_and_brief_description():
    n = {
        "concept_key": "kv_cache_memory",
        "title": "KV-Cache Autoregressive Reuse",
        "principle": "Caching `KV-cache` tensors in GQA/MQA avoids O(N^2) recomputation during Transformer decoding.",
        "supporting_context": ["PagedAttention mitigates VRAM fragmentation."],
        "examples": [{"title": "Decoding Step", "setup": "Long prompt", "walkthrough": "Reuse Key/Value blocks."}],
        "angles": [{"label": "mechanism", "body": "FlashAttention tiles Q, K, V in SRAM."}],
        "source_spans": [{"label": "Inference Optimization"}],
    }
    terms = extract_key_terms(n, ["Remember `RoPE` and KV-cache sizing."])
    lowered = {t.lower() for t in terms}
    assert "kv-cache" in lowered
    assert "rope" in lowered
    assert "pagedattention" in lowered
    assert "flashattention" in lowered
    assert len(terms) <= 25

    short = brief_description("First concise sentence. Second much longer elaboration that exceeds the limit.", limit=40)
    assert short == "First concise sentence."


def test_validate_check_understanding_rejects_bad_outputs():
    valid = {
        "verdict": "solid",
        "what_is_right": ["Clear mechanism."],
        "concept_feedback": [],
        "terminology_feedback": [],
        "important_omissions": [],
        "summary": "Well understood.",
    }
    assert validate_check_understanding(valid)["verdict"] == "solid"

    with pytest.raises(ValueError, match="verdict"):
        validate_check_understanding({**valid, "verdict": "great"})
    with pytest.raises(ValueError, match="summary"):
        validate_check_understanding({**valid, "summary": "   "})
    with pytest.raises(ValueError, match="command"):
        validate_check_understanding({**valid, "summary": "Run /prometeo_refresh b1 next."})


def test_cli_bites_refresh_check_envelopes(tmp_path, monkeypatch, capsys):
    db = tmp_path / "cli.sqlite"
    store = Store(str(db))
    store.update_settings(enable_fuzzing=False, timezone="UTC", day_rollover_hour=4)
    llm = Scripted({"cartographer": _tech_map(), "bite": _bite_llm, "check_understanding": _check_llm})
    runner = Runner(store, llm, now=lambda: NOW)
    _enroll_two(tmp_path, runner)
    runner.today()
    runner.done()
    store.close()

    monkeypatch.delenv("PROMETEO_BACKEND", raising=False)

    assert cli_main(["--db", str(db), "--json", "bites"]) == 0
    env_bites = json.loads(capsys.readouterr().out)
    assert env_bites["ok"] is True
    assert "[b1] LoRA Low-Rank Adaptation" in env_bites["messages"][0]
    assert "/prometeo_refresh <sub-id>" in env_bites["messages"][-1]
    assert env_bites["buttons"] == []

    # Refresh works with 0 model calls (no backend needed!)
    assert cli_main(["--db", str(db), "--json", "refresh", "b1"]) == 0
    env_refresh = json.loads(capsys.readouterr().out)
    assert env_refresh["ok"] is True
    assert env_refresh["phase"] == "DISCUSSING"
    assert any(b["event"] == "check" and b["arg"] == "b1" for b in env_refresh["buttons"])

    # Start understanding check via CLI (no model call yet)
    assert cli_main(["--db", str(db), "--json", "check", "b1"]) == 0
    env_check = json.loads(capsys.readouterr().out)
    assert env_check["ok"] is True
    assert env_check["phase"] == "CHECKING"
    assert env_check["state"]["focus"]["check"]["sub_id"] == "b1"
    assert "LoRA" in env_check["state"]["focus"]["check"]["key_terms"]
    assert "voice or text" in env_check["messages"][-1]
