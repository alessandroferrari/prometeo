"""JSON envelopes, message splitting, and phase buttons."""

from __future__ import annotations

import re

PART_LIMIT = 3_800
FENCE_RE = re.compile(r"^(```+|~~~+)")

HINTS = {
    "DISCUSSING": "`/prometeo_test` to start the check, or reply to keep going.",
    "BITE_DONE": "`/prometeo_another` for another bite, or `/prometeo_wrap` to wrap up.",
    "SCOPING": "",
    "SCOPING_DRAFT": "",
    "SYLLABUS_ACTIVE": "`/prometeo_today` to open the next idea.",
    "AWAITING_REPLY": "",
    "STOPPED": "`/prometeo_resume` to bring a stopped source back.",
}


def split_messages(text: str) -> list[str]:
    """Split a turn on paragraph boundaries, leaving fenced blocks intact."""
    if not text:
        return []
    blocks = _blocks(text)
    parts: list[str] = []
    current = ""
    for block in blocks:
        pieces = [block] if _is_fence(block) or len(block) <= PART_LIMIT else _split_plain(block)
        for piece in pieces:
            if not current:
                current = piece
                continue
            joined = f"{current}\n\n{piece}"
            if len(joined) <= PART_LIMIT:
                current = joined
            else:
                parts.append(current)
                current = piece
    if current:
        parts.append(current)
    return parts


def _blocks(text: str) -> list[str]:
    lines = text.split("\n")
    blocks: list[str] = []
    buf: list[str] = []
    in_fence = False
    fence_mark = ""

    def flush() -> None:
        nonlocal buf
        chunk = "\n".join(buf).strip("\n")
        buf = []
        if chunk:
            blocks.append(chunk)

    for line in lines:
        match = FENCE_RE.match(line.strip())
        if match and not in_fence:
            flush()
            in_fence = True
            fence_mark = match.group(1)[0]
            buf = [line]
            continue
        if in_fence:
            buf.append(line)
            if match and match.group(1)[0] == fence_mark:
                in_fence = False
                fence_mark = ""
                flush()
            continue
        if line.strip() == "":
            flush()
            continue
        buf.append(line)
    flush()
    return blocks


def _is_fence(block: str) -> bool:
    return bool(FENCE_RE.match(block.lstrip().splitlines()[0].strip())) if block else False


def _split_plain(block: str) -> list[str]:
    pieces: list[str] = []
    current = ""
    for line in block.split("\n"):
        candidate = line if not current else f"{current}\n{line}"
        if len(candidate) <= PART_LIMIT:
            current = candidate
            continue
        if current:
            pieces.append(current)
        while len(line) > PART_LIMIT:
            pieces.append(line[:PART_LIMIT])
            line = line[PART_LIMIT:]
        current = line
    if current:
        pieces.append(current)
    return pieces


def buttons_for(store, command: str) -> list[dict]:
    if command == "sessions":
        return [
            {"label": item["item_id"], "event": "use", "arg": item["item_id"]}
            for item in store.items()
            if item["phase"] != "STOPPED"
        ]
    if command == "resume":
        return [
            {"label": item["item_id"], "event": "resume", "arg": item["item_id"]}
            for item in store.items()
            if item["phase"] == "STOPPED"
        ]
    focus_id = store.focus()
    if not focus_id:
        return [
            {"label": item["item_id"], "event": "use", "arg": item["item_id"]}
            for item in store.items()
            if item["phase"] != "STOPPED"
        ]
    item = store.item(focus_id)
    phase = item["phase"]
    if phase == "DISCUSSING":
        return [
            {"label": "Go deeper", "event": "reply", "arg": "go deeper"},
            {"label": "Start check", "event": "test"},
        ]
    if phase == "BITE_DONE":
        return [
            {"label": "Another", "event": "another"},
            {"label": "Wrap up", "event": "wrap"},
        ]
    if phase == "SCOPING":
        if item["scope_draft"] is not None:
            return [
                {"label": "Map these", "event": "scope", "arg": "yes"},
                {"label": "Change", "event": "scope", "arg": "change"},
            ]
        if item["scope"] is not None:
            return [{"label": "Continue", "event": "scope", "arg": "yes"}]
        return [
            {"label": "Whole document", "event": "scope", "arg": "whole"},
            {"label": "A subset", "event": "scope", "arg": "subset"},
        ]
    if phase == "SYLLABUS_ACTIVE":
        return [{"label": "Today", "event": "today"}]
    if phase == "STOPPED":
        return [{"label": item["item_id"], "event": "resume", "arg": item["item_id"]}]
    return []


def hint_for(store) -> str:
    focus_id = store.focus()
    if not focus_id:
        return ""
    item = store.item(focus_id)
    if item["phase"] == "SCOPING" and item["scope_draft"] is not None:
        return HINTS["SCOPING_DRAFT"]
    return HINTS.get(item["phase"], "")


def with_hint(parts: list[str], hint: str) -> list[str]:
    if not hint:
        return parts
    if not parts:
        return [hint]
    last = parts[-1]
    joined = f"{last}\n\n{hint}"
    if len(joined) <= PART_LIMIT:
        return [*parts[:-1], joined]
    return [*parts, hint]
