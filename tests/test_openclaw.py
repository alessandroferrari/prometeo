"""OpenClaw backend and conversation CLI. Acceptance checks B1–B7, B18, B19, B22."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from prometeo.backends.openclaw_infer import OpenclawInferBackend, assemble_prompt
from prometeo.conversation import conversation_db
from prometeo.jsonout import split_messages
from prometeo.runner import Runner
from prometeo.skills import SkillFailure, call_skill, validate_scope
from prometeo.store import Store

ROOT = Path(__file__).resolve().parents[1]


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _envelope(obj: dict) -> _Proc:
    return _Proc(stdout=json.dumps(obj))


def test_b1_returns_object(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path))
    seen = {}

    def runner(cmd, **kwargs):
        seen["cmd"] = cmd
        assert kwargs.get("stdin") is not None
        body = {"nodes": [], "edges": []}
        return _envelope({"ok": True, "outputs": [{"text": json.dumps(body)}], "provider": "deepseek", "model": "deepseek-flash"})

    backend = OpenclawInferBackend(runner=runner)
    assert backend("cartographer", {"mode": "map"}, 0.2) == {"nodes": [], "edges": []}
    assert seen["cmd"][1:5] == ["infer", "model", "run", "--gateway"]
    assert backend.last["ok"] is True
    assert backend.last["provider"] == "deepseek"


def test_b1_local_transport_override(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path))
    monkeypatch.setenv("PROMETEO_INFER_TRANSPORT", "local")
    seen = {}

    def runner(cmd, **kwargs):
        seen["cmd"] = cmd
        return _envelope({"ok": True, "outputs": [{"text": json.dumps({"nodes": [], "edges": []})}]})

    backend = OpenclawInferBackend(runner=runner)
    assert backend("cartographer", {"mode": "map"}, 0.2) == {"nodes": [], "edges": []}
    assert seen["cmd"][1:5] == ["infer", "model", "run", "--local"]


def test_b2_strips_fence():
    body = {"section_ids": ["1"]}

    def runner(cmd, **kwargs):
        text = "```json\n" + json.dumps(body) + "\n```"
        return _envelope({"ok": True, "outputs": [{"text": text}]})

    backend = OpenclawInferBackend(runner=runner)
    assert backend("scope", {"answer": "intro"}, 0) == body


@pytest.mark.parametrize("stdout,code", [
    (json.dumps({"ok": False, "outputs": [{"text": "{}"}]}), 0),
    (json.dumps({"ok": True, "outputs": [{"text": ""}]}), 0),
    (json.dumps({"ok": True, "outputs": [{"text": "[1, 2]"}]}), 0),
    ("not json", 0),
    ("", 1),
])
def test_b3_failure_retries_without_state_change(tmp_path, stdout, code):
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return _Proc(returncode=code, stdout=stdout, stderr="provider exploded")

    backend = OpenclawInferBackend(runner=runner)

    def llm(skill, payload, temperature):
        return backend(skill, payload, temperature)

    db = tmp_path / "s.sqlite"
    store = Store(db)
    store.insert_item("note", "Note", "hash")
    store.insert_sections("note", [_section()])
    store.set_focus("note")
    before = store.item("note")["scope_draft"]
    result = Runner(store, llm).scope("the part about rivers and weather")
    assert "couldn't resolve" in result.lower()
    assert store.item("note")["scope_draft"] == before
    assert store.item("note")["phase"] == "SCOPING"
    assert len(calls) == 2
    second = calls[1][calls[1].index("--prompt") + 1]
    assert "validation_error" in second
    with pytest.raises(SkillFailure):
        call_skill(llm, "scope", {"outline": [], "answer": "x"}, validate_scope, 0)
    store.close()


def test_b4_prompt_limit_skips_subprocess():
    started = {"n": 0}

    def runner(cmd, **kwargs):
        started["n"] += 1
        return _Proc()

    backend = OpenclawInferBackend(runner=runner)
    with pytest.raises(RuntimeError, match="cartographer"):
        backend("cartographer", {"section": {"text": "x" * 130_000}}, 0)
    assert started["n"] == 0


def test_b5_refuses_judge_samples(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("PROMETEO_HOME", str(home))
    monkeypatch.setenv("PROMETEO_BACKEND", "openclaw-infer")
    key = "telegram:default:5"
    db = conversation_db(key)
    db.parent.mkdir(parents=True)
    store = Store(db)
    store.update_settings(judge_samples=3)
    store.close()
    result = _cli(tmp_path, ["--conversation", key, "--json", "sessions"], monkeypatch)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "judge_samples" in payload["error"]
    assert result.returncode == 1


def test_b6_backend_requires_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_BACKEND", "openclaw-infer")
    monkeypatch.chdir(tmp_path)
    result = _cli(tmp_path, ["--json", "sessions"], monkeypatch)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert result.returncode == 1
    assert not (tmp_path / "prometeo.sqlite").exists()
    assert list(tmp_path.rglob("*.sqlite")) == []


def test_b7_conversations_are_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path / "home"))
    first = "telegram:default:111"
    second = "telegram:default:-100222"
    db = conversation_db(first)
    db.parent.mkdir(parents=True)
    store = Store(db)
    store.insert_item("attn", "Attention", "h1")
    store.set_focus("attn")
    store.save_pending({
        "item_id": "attn",
        "bite_id": "b7Kq2",
        "concept_key": "attn_idea",
        "kind": "new",
        "pending_phase": "discussing",
        "transcript": [],
        "probe": None,
        "answer": None,
        "last_outbound": "lesson",
    })
    item = store.item("attn")
    item["phase"] = "DISCUSSING"
    store.save_item_flags(item)
    store.close()
    sessions = json.loads(_cli(tmp_path, ["--conversation", second, "--json", "sessions"], monkeypatch).stdout)
    assert sessions["ok"] is True
    assert "attn" not in "\n".join(sessions["messages"])
    reply = json.loads(_cli(tmp_path, ["--conversation", second, "--json", "reply", "hello"], monkeypatch).stdout)
    assert "No session is focused" in "\n".join(reply["messages"])
    again = Store(conversation_db(first))
    assert again.pending("attn")["bite_id"] == "b7Kq2"
    assert again.pending("attn")["answer"] is None
    again.close()


def test_b18_splits_around_fence():
    figure = "```\n" + ("recurrent → attention\n" * 20) + "```"
    body = "Session: Attention · attn_2017 · discussing\n" + ("paragraph of teaching. " * 400)
    text = body + "\n\n" + figure + "\n\n" + ("more teaching after the figure. " * 200)
    assert len(text) > 9_000
    parts = split_messages(text)
    assert parts
    assert all(len(part) <= 3_800 for part in parts)
    assert parts[0].startswith("Session:")
    assert all(not part.startswith("Session:") for part in parts[1:])
    joined = "\n\n".join(parts)
    assert figure in joined
    assert joined.count("```") == 2


def test_b19_morning_all(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("PROMETEO_HOME", str(home))
    monkeypatch.setenv("PROMETEO_NOW", "2026-09-24T10:00:00+00:00")
    due = "telegram:default:1"
    sent = "telegram:default:2"
    early = "telegram:default:3"
    _seed(due, morning_hour=8, last_day="2026-09-23")
    _seed(sent, morning_hour=8, last_day="2026-09-24")
    _seed(early, morning_hour=23, last_day=None)
    result = _cli(tmp_path, ["--json", "morning", "--all"], monkeypatch)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert result.returncode == 0
    assert len(lines) == 1
    assert lines[0]["conversation"] == due
    assert lines[0]["route"]["target"] == "1"
    assert lines[0]["messages"]
    assert Store(conversation_db(due)).settings()["last_morning_day"] == "2026-09-24"
    assert Store(conversation_db(sent)).settings()["last_morning_day"] == "2026-09-24"
    assert Store(conversation_db(early)).settings()["last_morning_day"] is None


def test_text_status_and_ingest_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path / "home"))
    key = "telegram:default:9"
    missing = _cli_stdin(tmp_path, ["--conversation", key, "--json", "text", "-"], "")
    assert missing.returncode == 3
    assert missing.stdout == ""
    status = json.loads(_cli(tmp_path, ["--conversation", key, "--json", "status"], monkeypatch).stdout)
    assert status["focus"] is None
    ingested = _cli_stdin(
        tmp_path,
        ["--conversation", key, "--json", "ingest", "-", "--name", "note.md"],
        b"# Rivers\n\nA river finds the sea.\n",
    )
    payload = json.loads(ingested.stdout)
    assert ingested.returncode == 0
    assert payload["ok"] is True
    assert payload["phase"] == "SCOPING"
    assert payload["state"]["focus"]["phase"] == "SCOPING"
    assert "scope" in payload["state"]["allowed"]
    assert [button["label"] for button in payload["buttons"]] == ["Whole document", "A subset"]
    assert "/prometeo_" not in "\n".join(payload["messages"])
    subset = json.loads(_cli_stdin(tmp_path, ["--conversation", key, "--json", "text", "-"], "subset").stdout)
    assert "Which part?" in "\n".join(subset["messages"])
    assert [button["label"] for button in subset["buttons"]] == ["Whole document", "A subset"]
    claimed = _cli_stdin(tmp_path, ["--conversation", key, "--json", "text", "-"], "whole")
    body = json.loads(claimed.stdout)
    text = "\n".join(body["messages"])
    assert "Mapping stopped" in text
    assert "Confirm with yes" not in text
    assert "/prometeo_" not in text


def test_model_call_is_kept_when_the_skill_fails(tmp_path, monkeypatch):
    home = tmp_path / "bin"
    home.mkdir()
    fake = home / "openclaw"
    fake.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{home}:{os.environ['PATH']}")
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROMETEO_BACKEND", "openclaw-infer")
    key = "telegram:default:4"
    db = conversation_db(key)
    db.parent.mkdir(parents=True)
    store = Store(db)
    store.insert_item("note", "Note", "hash")
    store.insert_sections("note", [_section()])
    store.set_focus("note")
    store.close()
    result = _cli(tmp_path, ["--conversation", key, "--json", "scope", "the part about rivers and weather"], monkeypatch)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    again = Store(conversation_db(key))
    assert again.item("note")["scope_draft"] is None
    assert len(again.model_calls()) == 2
    assert all(row["ok"] == 0 for row in again.model_calls())
    again.close()


def test_ingest_without_a_file_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETEO_HOME", str(tmp_path / "home"))
    result = _cli(tmp_path, ["--conversation", "telegram:default:1", "--json", "ingest", "."], monkeypatch)
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert payload["ok"] is False
    assert "PDF" in payload["error"]
    assert "Errno 21" not in payload["error"]


def test_prompt_names_validation_error():
    text = assemble_prompt("judge", {"reply": "because", "validation_error": "quote missing"})
    assert "validation_error" in text
    assert "Return exactly one JSON object" in text


def _cli(tmp_path, args, monkeypatch, stdin=None):
    del monkeypatch
    env = os.environ.copy()
    completed = subprocess.run(
        [str(ROOT / ".venv/bin/prometeo"), *args],
        cwd=tmp_path,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed


def _cli_stdin(tmp_path, args, stdin):
    env = os.environ.copy()
    binary = stdin if isinstance(stdin, bytes) else None
    completed = subprocess.run(
        [str(ROOT / ".venv/bin/prometeo"), *args],
        cwd=tmp_path,
        env=env,
        input=binary if binary is not None else stdin,
        capture_output=True,
        text=binary is None,
        check=False,
    )
    if binary is not None:
        completed.stdout = completed.stdout.decode()
        completed.stderr = completed.stderr.decode()
    return completed


def _seed(key: str, morning_hour: int, last_day: str | None) -> None:
    path = conversation_db(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(path)
    route = {"channel": "telegram", "account": "default", "target": key.rsplit(":", 1)[-1], "thread": None}
    store.ensure_route(key, route)
    store.set_morning_hour(morning_hour)
    if last_day:
        store.set_last_morning_day(last_day)
    store.insert_item("note", "Note", f"hash-{key}")
    store.set_focus("note")
    store.close()


def test_mapping_reports_each_phase(tmp_path):
    from prometeo.ingest import Section

    def llm(skill, payload, temperature):
        return {"nodes": [], "edges": []}

    notes = []
    store = Store(tmp_path / "s.sqlite")
    store.insert_item("note", "Note", "hash")
    store.insert_sections("note", [Section("1", None, 1, 0, "Rivers", "A river finds the sea.")])
    store.set_focus("note")
    Runner(store, llm, progress=notes.append).scope("whole")
    assert notes[0] == "Mapping started. 1 part."
    assert "Mapped 1 of 1." in notes
    assert notes[-1] == "Building the concept graph."


def test_a_finished_chunk_is_kept_when_mapping_stops(tmp_path):
    from prometeo.ingest import Section

    seen = {"n": 0}

    def llm(skill, payload, temperature):
        seen["n"] += 1
        if seen["n"] > 1:
            raise RuntimeError("boom")
        return {"nodes": [], "edges": []}

    store = Store(tmp_path / "s.sqlite")
    store.insert_item("note", "Note", "hash")
    store.insert_sections("note", [Section("0", None, 1, 0, "Front", "a\n\n" + ("x" * 7000))])
    store.set_focus("note")
    text = Runner(store, llm).scope("whole")
    assert "Mapping stopped" in text
    assert store.item("note")["scope"]["mode"] == "whole"
    assert store.conn.execute("SELECT count(*) FROM chunk_outputs").fetchone()[0] == 1


def test_wrapped_syllabus_active_shows_another_button(tmp_path):
    from datetime import datetime, timezone
    from prometeo.jsonout import buttons_for, hint_for
    from prometeo.store import Store

    store = Store(tmp_path / "s.sqlite")
    store.insert_item("note", "Note", "hash")
    item = store.item("note")
    item["phase"] = "SYLLABUS_ACTIVE"
    item["day_closed_until"] = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
    store.save_item_flags(item)
    store.set_focus("note")
    assert buttons_for(store, "today") == [{"label": "Another", "event": "another"}]
    assert "/prometeo_another" in hint_for(store)
    store.close()


def _section():
    from prometeo.ingest import Section

    return Section("1", None, 1, 0, "Rivers", "A river finds the sea.")
