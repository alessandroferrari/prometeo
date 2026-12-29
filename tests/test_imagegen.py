"""Tests for NanoBanana 3 image generation, bite/coach visual judgment, and CLI image command."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from prometeo.imagegen import DEFAULT_IMAGE_MODEL, GeminiImageBackend, image_dir, resolve_api_key
from prometeo.jsonout import buttons_for
from prometeo.skills import validate_open_coach
from test_acceptance import Scripted, _two_node_map, make_runner, write_md

ROOT = Path(__file__).resolve().parents[1]


class _FakeResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_validate_open_coach_image_field():
    assert validate_open_coach({"messages": ["Hello"]}) == {"messages": ["Hello"]}
    assert validate_open_coach({"messages": ["Hello"], "image": {"needed": False}}) == {
        "messages": ["Hello"],
        "image": {"needed": False},
    }
    valid = validate_open_coach({
        "messages": ["Hello"],
        "image": {"needed": True, "prompt": "Diagram of attention weights", "caption": "Attention weight flow."},
    })
    assert valid["image"] == {
        "needed": True,
        "prompt": "Diagram of attention weights",
        "caption": "Attention weight flow.",
    }
    with pytest.raises(ValueError, match="image.prompt"):
        validate_open_coach({"messages": ["Hello"], "image": {"needed": True, "prompt": "   "}})
    with pytest.raises(ValueError, match="image.needed"):
        validate_open_coach({"messages": ["Hello"], "image": {"needed": "yes", "prompt": "x"}})
    with pytest.raises(ValueError, match="command"):
        validate_open_coach({"messages": ["Hello"], "image": {"needed": True, "prompt": "Run /prometeo_today"}})


def test_gemini_image_backend_calls_nanobanana3_and_saves_file(tmp_path):
    seen = {}
    png_bytes = b"\x89PNG\r\n\x1a\nfakeimagebytes"

    def fake_open(req, timeout=None):
        seen["url"] = req.full_url
        seen["headers"] = dict(req.header_items())
        seen["body"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        return _FakeResponse({
            "candidates": [{
                "content": {
                    "parts": [{
                        "inlineData": {
                            "mimeType": "image/jpeg",
                            "data": base64.b64encode(png_bytes).decode("ascii"),
                        }
                    }]
                }
            }]
        })

    backend = GeminiImageBackend(opener=fake_open, api_key="test-key-123", out_dir=tmp_path)
    result = backend("Clean diagram of gradient descent", "Gradient descent trajectory.")

    assert seen["url"].endswith(f"/models/{DEFAULT_IMAGE_MODEL}:generateContent")
    assert DEFAULT_IMAGE_MODEL == "gemini-nano-banana-3"
    assert seen["headers"].get("X-goog-api-key") == "test-key-123"
    assert seen["body"]["generationConfig"] == {"responseModalities": ["IMAGE"]}
    assert seen["body"]["contents"][0]["parts"][0]["text"] == "Clean diagram of gradient descent"

    saved = Path(result["path"])
    assert saved.is_file()
    assert saved.suffix == ".jpg"
    assert saved.read_bytes() == png_bytes
    assert result["mime_type"] == "image/jpeg"
    assert result["caption"] == "Gradient descent trajectory."
    assert backend.last["ok"] is True
    assert backend.last["model"] == "gemini-nano-banana-3"
    assert backend.last["skill"] == "image"


def test_resolve_api_key_priority_and_image_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("PROMETEO_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("PROMETEO_GEMINI_KEY_FILE", raising=False)
    keyfile = tmp_path / "gemini"
    keyfile.write_text("GEMINI_API_KEY=from-file-key\n", encoding="utf-8")
    monkeypatch.setenv("PROMETEO_GEMINI_KEY_FILE", str(keyfile))
    assert resolve_api_key() == "from-file-key"

    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    assert resolve_api_key() == "env-key"

    monkeypatch.delenv("PROMETEO_IMAGE_DIR", raising=False)
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    openclaw_home = tmp_path / ".openclaw" / "prometeo"
    monkeypatch.setenv("PROMETEO_HOME", str(openclaw_home))
    assert image_dir() == tmp_path / ".openclaw" / "media" / "prometeo"


def test_runner_open_bite_and_coach_generate_images_when_judged_needed(tmp_path):
    generated = []

    def fake_image_gen(prompt: str, caption: str = "") -> dict:
        generated.append((prompt, caption))
        p = tmp_path / f"img_{len(generated)}.jpg"
        p.write_bytes(b"img")
        return {"path": str(p), "mime_type": "image/jpeg", "caption": caption}

    def bite_handler(payload):
        if payload["turn"] == "open":
            return {
                "messages": ["Attention connects every token directly to every other token."],
                "image": {
                    "needed": True,
                    "prompt": "Diagram of all-to-all attention edges vs sequential RNN path.",
                    "caption": "Direct attention connections vs recurrent steps.",
                },
            }
        last_user = payload["transcript"][-1]["text"]
        if "diagram" in last_user.lower():
            return {
                "messages": ["Here is the Q, K, V matrix multiplication flow."],
                "image": {
                    "needed": True,
                    "prompt": "Diagram of Q times K transpose scaled and softmaxed times V.",
                    "caption": "Scaled dot-product attention flow.",
                },
            }
        return {"messages": ["Good question — scaling avoids softmax saturation."], "image": {"needed": False}}

    llm = Scripted({"cartographer": _two_node_map, "bite": bite_handler})
    runner = make_runner(tmp_path, llm)
    runner._image_gen = fake_image_gen
    runner.ingest(write_md(tmp_path, "src.md", "# Root\n\nroot text\n\n# Child\n\nchild text\n"))
    runner.scope("whole")

    # Opening a bite with image.needed=True generates an image
    out = runner.today()
    assert "Attention connects" in out
    assert len(runner.last_media) == 1
    assert runner.last_media[0]["caption"] == "Direct attention connections vs recurrent steps."
    assert len(generated) == 1

    # Ordinary clarification reply without image.needed does not generate an image
    runner.reply("Why divide by sqrt(d_k)?")
    assert runner.last_media == []
    assert len(generated) == 1

    # Clarification reply requesting a visualization generates an image
    runner.reply("Can you show me a diagram of Q, K, V?")
    assert len(runner.last_media) == 1
    assert runner.last_media[0]["caption"] == "Scaled dot-product attention flow."
    assert len(generated) == 2

    # Standalone image command returns no phase buttons
    assert buttons_for(runner.store, "image") == []


def test_runner_swallows_image_gen_failure_without_breaking_bite(tmp_path):
    def broken_image_gen(prompt: str, caption: str = "") -> dict:
        raise RuntimeError("API quota exceeded")

    def bite_handler(payload):
        return {
            "messages": ["Textual lesson still arrives cleanly."],
            "image": {"needed": True, "prompt": "Some diagram", "caption": "Diagram."},
        }

    llm = Scripted({"cartographer": _two_node_map, "bite": bite_handler})
    runner = make_runner(tmp_path, llm)
    runner._image_gen = broken_image_gen
    runner.ingest(write_md(tmp_path, "src.md", "# Root\n\nroot text\n"))
    runner.scope("whole")

    out = runner.today()
    assert "Textual lesson still arrives cleanly." in out
    assert runner.last_media == []
    assert runner.store.item(runner.store.focus())["phase"] == "DISCUSSING"


def test_cli_image_command_reports_error_when_disabled(tmp_path):
    env = {**os.environ, "PROMETEO_HOME": str(tmp_path / "home"), "PROMETEO_IMAGE_ENABLED": "0"}
    completed = subprocess.run(
        [str(ROOT / ".venv/bin/prometeo"), "--conversation", "telegram:default:1", "--json", "image", "draw a tree"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 1
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert "not configured" in payload["error"]
