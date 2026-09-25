"""One-shot completions through `openclaw infer model run`."""

from __future__ import annotations

import json
import os
import subprocess
import time
from importlib import resources
from pathlib import Path

PROMPT_LIMIT = 120_000


class OpenclawInferBackend:
    supports_temperature = False
    name = "openclaw-infer"

    def __init__(self, runner=None):
        self._runner = runner or subprocess.run
        self.last: dict | None = None

    def __call__(self, skill: str, payload: dict, temperature: float) -> dict:
        del temperature  # this backend has no temperature flag
        prompt = assemble_prompt(skill, payload)
        size = len(prompt.encode("utf-8"))
        started = time.perf_counter()
        meta = {
            "skill": skill,
            "turn": payload.get("turn") if skill == "bite" else None,
            "backend": self.name,
            "provider": None,
            "model": os.environ.get("PROMETEO_MODEL"),
            "prompt_bytes": size,
            "elapsed_ms": 0,
            "ok": False,
            "error": None,
        }
        try:
            if size > PROMPT_LIMIT:
                raise RuntimeError(f"prompt for {skill} is {size} bytes, over the {PROMPT_LIMIT} byte limit")
            proc = self._runner(build_command(prompt), capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=_timeout())
            elapsed = int((time.perf_counter() - started) * 1000)
            meta["elapsed_ms"] = elapsed
            if proc.returncode != 0:
                raise RuntimeError(_stderr(proc.stderr))
            envelope = _parse_stdout(proc.stdout)
            if envelope.get("ok") is not True:
                raise RuntimeError(_stderr(proc.stderr) or "infer ok is not true")
            meta["provider"] = envelope.get("provider")
            if envelope.get("model"):
                meta["model"] = envelope.get("model")
            outputs = envelope.get("outputs") or []
            text = ""
            if outputs and isinstance(outputs[0], dict):
                text = outputs[0].get("text") or ""
            if not str(text).strip():
                raise RuntimeError(_stderr(proc.stderr) or "infer returned empty text")
            parsed = _parse_reply(str(text))
            meta["ok"] = True
            self.last = meta
            return parsed
        except subprocess.TimeoutExpired as exc:
            meta["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
            meta["error"] = f"infer timed out after {_timeout()}s"
            self.last = meta
            raise RuntimeError(meta["error"]) from exc
        except Exception as exc:
            meta["elapsed_ms"] = meta["elapsed_ms"] or int((time.perf_counter() - started) * 1000)
            meta["error"] = str(exc)[:500]
            self.last = meta
            raise


def assemble_prompt(skill: str, payload: dict) -> str:
    instructions = _prompt_text(skill).strip()
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        f"{instructions}\n\n"
        "## Output\n"
        "Return exactly one JSON object and nothing else. No prose before or after it, no code fence.\n"
        "If the input contains validation_error, fix that error and return a valid object.\n\n"
        "## Input\n"
        f"{body}\n"
    )


def _prompt_text(skill: str) -> str:
    local = Path(__file__).resolve().parents[1] / "prompts" / f"{skill}.md"
    if local.is_file():
        return local.read_text(encoding="utf-8")
    return resources.files("prometeo").joinpath(f"prompts/{skill}.md").read_text(encoding="utf-8")


def build_command(prompt: str) -> list[str]:
    binary = os.environ.get("PROMETEO_OPENCLAW_BIN") or "openclaw"
    transport = "--gateway" if os.environ.get("PROMETEO_INFER_TRANSPORT") == "gateway" else "--local"
    command = [binary, "infer", "model", "run", transport, "--json", "--prompt", prompt]
    model = os.environ.get("PROMETEO_MODEL")
    thinking = os.environ.get("PROMETEO_THINKING")
    if model:
        command.extend(["--model", model])
    if thinking:
        command.extend(["--thinking", thinking])
    return command


def _timeout() -> float:
    raw = os.environ.get("PROMETEO_MODEL_TIMEOUT_S", "300")
    return float(raw)


def _stderr(text: str | None) -> str:
    return (text or "").strip()[:500] or "infer failed"


def _parse_stdout(stdout: str) -> dict:
    text = stdout.strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = None
        for line in text.splitlines():
            if line.startswith("{"):
                start = text.index(line)
                break
        if start is None:
            raise RuntimeError("infer stdout is not JSON")
        parsed = json.loads(text[start:])
    if not isinstance(parsed, dict):
        raise RuntimeError("infer stdout is not a JSON object")
    return parsed


def _parse_reply(text: str) -> dict:
    body = text.strip()
    if body.startswith("```"):
        lines = body.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        body = "\n".join(lines).strip()
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise RuntimeError("skill reply is not a JSON object")
    return parsed
