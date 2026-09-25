"""Conversation keys, database paths, and the claim-state file."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

SLUG_RE = re.compile(r"[^A-Za-z0-9_-]")


def prometeo_home() -> Path:
    if os.environ.get("PROMETEO_HOME"):
        return Path(os.environ["PROMETEO_HOME"])
    state = os.environ.get("OPENCLAW_STATE_DIR")
    if state:
        return Path(state) / "prometeo"
    return Path.home() / ".openclaw" / "prometeo"


def parse_key(key: str) -> dict:
    thread = None
    body = key
    head, sep, tail = key.rpartition(":t")
    if sep and tail and ":" not in tail and head.count(":") >= 2:
        thread = tail
        body = head
    channel, account, target = body.split(":", 2)
    return {"channel": channel, "account": account, "target": target, "thread": thread}


def slug_for(key: str) -> str:
    slug = SLUG_RE.sub("_", key)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return f"{slug}_{digest}"


def conversation_db(key: str) -> Path:
    return prometeo_home() / "conversations" / f"{slug_for(key)}.sqlite"


def state_path(key: str) -> Path:
    return prometeo_home() / "conversations" / f"{slug_for(key)}.state.json"


def write_state(key: str, state: dict) -> None:
    path = state_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "conversation": key,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **state,
    }
    tmp = path.with_suffix(".state.json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
