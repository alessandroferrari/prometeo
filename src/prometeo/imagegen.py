"""Image generation via Gemini NanoBanana 3 (`gemini-nano-banana-3`)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_IMAGE_MODEL = "gemini-nano-banana-3"
DEFAULT_IMAGE_TIMEOUT_S = 90.0
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def image_enabled() -> bool:
    raw = os.environ.get("PROMETEO_IMAGE_ENABLED", "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    return resolve_api_key() is not None


def image_model() -> str:
    return (os.environ.get("PROMETEO_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL).strip() or DEFAULT_IMAGE_MODEL


def image_timeout() -> float:
    raw = os.environ.get("PROMETEO_IMAGE_TIMEOUT_S")
    if raw:
        try:
            return max(5.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_IMAGE_TIMEOUT_S


def resolve_api_key() -> str | None:
    for var in ("PROMETEO_GEMINI_API_KEY", "GEMINI_API_KEY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return _clean_key(val)
    key_file = (os.environ.get("PROMETEO_GEMINI_KEY_FILE") or "").strip()
    candidates = [Path(key_file)] if key_file else []
    candidates.append(Path.home() / "gemini")
    for path in candidates:
        try:
            if path.is_file():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    return _clean_key(text)
        except OSError:
            continue
    return None


def _clean_key(raw: str) -> str:
    line = raw.splitlines()[0].strip()
    if "=" in line and not line.startswith("AQ."):
        line = line.split("=", 1)[1].strip()
    return line.strip("\"'")


def image_dir() -> Path:
    explicit = (os.environ.get("PROMETEO_IMAGE_DIR") or "").strip()
    if explicit:
        return Path(explicit)
    state_dir = (os.environ.get("OPENCLAW_STATE_DIR") or "").strip()
    if state_dir:
        return Path(state_dir) / "media" / "prometeo"
    home_override = (os.environ.get("PROMETEO_HOME") or "").strip()
    if home_override:
        home_path = Path(home_override)
        # When PROMETEO_HOME is ~/.openclaw/prometeo, save under ~/.openclaw/media/prometeo
        # so OpenClaw's default local media roots allow delivery over both adapter and CLI.
        if home_path.parent.name == ".openclaw":
            return home_path.parent / "media" / "prometeo"
        return home_path / "images"
    return Path.home() / ".openclaw" / "media" / "prometeo"


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """Prefer IPv4 when connecting to Google APIs (avoids VPS IPv6 geolocation blocks)."""

    def connect(self):
        infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            super().connect()
            return
        sock = None
        last_err = None
        for af, socktype, proto, _canonname, sa in infos:
            try:
                sock = socket.socket(af, socktype, proto)
                if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sa)
                break
            except OSError as exc:
                last_err = exc
                if sock is not None:
                    sock.close()
                    sock = None
        if sock is None:
            raise last_err or OSError(f"Unable to connect to {self.host}:{self.port} over IPv4")
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self):
        super().__init__(context=ssl.create_default_context())

    def https_open(self, req):
        return self.do_open(_IPv4HTTPSConnection, req, context=self._context)


def _default_open(req: urllib.request.Request, timeout: float):
    return urllib.request.build_opener(_IPv4HTTPSHandler()).open(req, timeout=timeout)


class GeminiImageBackend:
    name = "gemini-image"

    def __init__(self, opener=None, model: str | None = None, api_key: str | None = None, out_dir: Path | None = None):
        self._opener = opener or _default_open
        self._model = model
        self._api_key = api_key
        self._out_dir = out_dir
        self.last: dict | None = None

    def __call__(self, prompt: str, caption: str = "") -> dict:
        clean_prompt = str(prompt or "").strip()
        clean_caption = str(caption or "").strip()[:900]
        model = self._model or image_model()
        started = time.perf_counter()
        meta = {
            "skill": "image",
            "turn": None,
            "backend": self.name,
            "provider": "google",
            "model": model,
            "prompt_bytes": len(clean_prompt.encode("utf-8")),
            "elapsed_ms": 0,
            "ok": False,
            "error": None,
        }
        try:
            if not clean_prompt:
                raise RuntimeError("image prompt is empty")
            key = self._api_key or resolve_api_key()
            if not key:
                raise RuntimeError("Gemini API key is not configured (set GEMINI_API_KEY or ~/gemini)")
            url = f"{API_BASE}/{model}:generateContent"
            payload = {
                "contents": [{"parts": [{"text": clean_prompt}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": key,
                },
                method="POST",
            )
            try:
                with self._opener(req, timeout=image_timeout()) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:  # noqa: BLE001
                    detail = str(exc)
                raise RuntimeError(f"Gemini image API HTTP {exc.code}: {detail}") from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Gemini image API error: {exc}") from exc

            img_bytes, mime_type = _extract_image(body)
            out_path = _write_image(self._out_dir or image_dir(), img_bytes, mime_type)
            meta["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
            meta["ok"] = True
            self.last = meta
            return {
                "path": str(out_path),
                "mime_type": mime_type,
                "caption": clean_caption,
            }
        except Exception as exc:  # noqa: BLE001
            meta["elapsed_ms"] = meta["elapsed_ms"] or int((time.perf_counter() - started) * 1000)
            meta["error"] = str(exc)[:500]
            self.last = meta
            raise


def _extract_image(body: dict) -> tuple[bytes, str]:
    candidates = body.get("candidates") or []
    for candidate in candidates:
        content = candidate.get("content") if isinstance(candidate, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data"):
                mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png").lower()
                raw = base64.b64decode(inline["data"])
                if raw:
                    return raw, mime
    raise RuntimeError("Gemini image API returned no image data")


def _write_image(directory: Path, data: bytes, mime_type: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    ext = MIME_EXT.get(mime_type, ".png")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"prometeo_{stamp}_{secrets.token_hex(4)}{ext}"
    target = directory / name
    tmp = directory / f".{name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return target
