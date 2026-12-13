"""Markdown and JSON bundle ingest."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*$")
FENCE_RE = re.compile(r"^(```+|~~~+)")
NUMBERED_RE = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+[A-Z]")
NUMBERED_SPLIT_MIN = 30_000
CONVERTED_EXTENSIONS = {".pdf", ".epub", ".docx"}
CONVERT_TIMEOUT_S = 10 * 60


@dataclass
class Section:
    section_id: str
    parent_id: str | None
    level: int
    order: int
    label: str
    text: str


@dataclass
class Bundle:
    title: str
    sections: list[Section] = field(default_factory=list)


def parse_markdown(text: str, filename: str) -> Bundle:
    lines = text.splitlines()
    in_fence = False
    fence_mark = ""
    headings: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        fence = FENCE_RE.match(line.strip())
        if fence:
            mark = fence.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_mark = mark
            elif mark == fence_mark:
                in_fence = False
                fence_mark = ""
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))

    sections: list[Section] = []
    first_heading_line = headings[0][0] if headings else len(lines)
    front = "\n".join(lines[:first_heading_line]).strip()
    if front:
        sections.append(
            Section("0", None, 1, 0, "Front matter", "\n".join(lines[:first_heading_line]).strip())
        )

    stack: list[tuple[int, str, int]] = []
    sibling_counts: dict[str | None, int] = {}
    for position, (line_no, hashes, label) in enumerate(headings):
        while stack and stack[-1][0] >= hashes:
            stack.pop()
        parent_id = stack[-1][1] if stack else None
        count = sibling_counts.get(parent_id, 0) + 1
        sibling_counts[parent_id] = count
        section_id = f"{parent_id}.{count}" if parent_id else str(count)
        level = (stack[-1][2] + 1) if stack else 1
        next_line = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        # Text only until the next heading that is a child or a sibling-or-higher.
        # The next heading in document order always ends this section's own text,
        # because a later heading is either a descendant or a following section.
        body_lines = lines[line_no + 1 : next_line]
        # If the next heading is a child, this body is correct (up to first child).
        # If a deeper heading is not the immediate next line block, document order
        # already stops at the first following heading.
        sections.append(
            Section(
                section_id,
                parent_id,
                level,
                len(sections),
                label,
                "\n".join(body_lines).strip(),
            )
        )
        stack.append((hashes, section_id, level))

    title = filename
    for section in sections:
        if section.parent_id is None and section.section_id != "0":
            title = section.label
            break
    if len(sections) == 1 and len(sections[0].text) > NUMBERED_SPLIT_MIN:
        numbered = _split_numbered(sections[0].text)
        if numbered:
            sections = numbered
    return Bundle(title=title, sections=sections)


def _split_numbered(text: str) -> list[Section] | None:
    """Sections from numbered heading lines, accepted only when each number follows the last."""
    lines = text.splitlines()
    in_fence = False
    fence_mark = ""
    path: list[int] = []
    found: list[tuple[int, list[int], str]] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        fence = FENCE_RE.match(stripped)
        if fence:
            mark = fence.group(1)[0]
            if not in_fence:
                in_fence, fence_mark = True, mark
            elif mark == fence_mark:
                in_fence, fence_mark = False, ""
            continue
        if in_fence or len(stripped) > 80:
            continue
        match = NUMBERED_RE.match(stripped)
        if not match:
            continue
        number = [int(part) for part in match.group(1).split(".")]
        if not _follows(path, number):
            continue
        found.append((index, number, stripped))
        path = number
    if len(found) < 3:
        return None
    sections: list[Section] = []
    front = "\n".join(lines[: found[0][0]]).strip()
    if front:
        sections.append(Section("0", None, 1, 0, "Front matter", front))
    for position, (line_no, number, label) in enumerate(found):
        end = found[position + 1][0] if position + 1 < len(found) else len(lines)
        section_id = ".".join(str(part) for part in number)
        parent_id = ".".join(str(part) for part in number[:-1]) or None
        body = "\n".join(lines[line_no + 1 : end]).strip()
        sections.append(Section(section_id, parent_id, len(number), len(sections), label, body))
    return sections


def _follows(path: list[int], number: list[int]) -> bool:
    if not path:
        return number == [1]
    if number == [*path, 1]:
        return True
    for depth in range(len(path)):
        if number == [*path[:depth], path[depth] + 1]:
            return True
    return False


def parse_json_bundle(data: bytes) -> Bundle:
    raw = json.loads(data)
    if not isinstance(raw, dict) or "sections" not in raw or "title" not in raw:
        raise ValueError("bundle needs title and sections")
    sections_raw = raw["sections"]
    if not isinstance(sections_raw, list):
        raise ValueError("sections must be a list")
    seen: set[str] = set()
    orders: list[int] = []
    sections: list[Section] = []
    for entry in sections_raw:
        section_id = str(entry["section_id"])
        if section_id in seen:
            raise ValueError(f"duplicate section id {section_id}")
        seen.add(section_id)
        parent = entry.get("parent_id")
        parent_id = str(parent) if parent not in (None, "") else None
        order = int(entry["order"])
        orders.append(order)
        sections.append(
            Section(
                section_id=section_id,
                parent_id=parent_id,
                level=int(entry["level"]),
                order=order,
                label=str(entry["label"]),
                text=str(entry.get("text") or ""),
            )
        )
    if orders != sorted(orders) and set(orders) != set(range(len(sections))):
        raise ValueError("order is not a permutation")
    if set(orders) != set(range(len(sections))):
        raise ValueError("order is not a permutation")
    for section in sections:
        if section.parent_id is not None and section.parent_id not in seen:
            raise ValueError(f"missing parent {section.parent_id}")
    return Bundle(title=str(raw["title"]), sections=sections)


def needs_conversion(path: str, data: bytes | None = None) -> bool:
    ext = Path(path).suffix.lower()
    if ext in CONVERTED_EXTENSIONS:
        return True
    if data is not None and data.startswith(b"%PDF-"):
        return True
    return False


def convert_to_markdown(
    path: str,
    data: bytes | None = None,
    pdf2md_cmd: str | None = None,
    timeout_s: int = CONVERT_TIMEOUT_S,
) -> tuple[bytes, str]:
    """Convert a PDF/EPUB/DOCX file or byte buffer to markdown using PROMETEO_PDF2MD."""
    template = (pdf2md_cmd if pdf2md_cmd is not None else os.environ.get("PROMETEO_PDF2MD", "")).strip()
    ext = Path(path).suffix.lower() or ".pdf"
    if not template:
        raise RuntimeError(f"Prometeo cannot read {ext} files here: PROMETEO_PDF2MD is not set.")
    tokens = shlex.split(template)
    if not tokens:
        raise RuntimeError(f"Prometeo cannot read {ext} files here: PROMETEO_PDF2MD is empty.")
    stem = Path(path).stem or "document"
    with tempfile.TemporaryDirectory(prefix="prometeo-") as scratch:
        if data is not None:
            src_path = Path(scratch) / f"{stem}{ext}"
            src_path.write_bytes(data)
            in_arg = str(src_path)
        else:
            in_arg = path
        out_path = Path(scratch) / f"{stem}.md"
        cmd = [part.replace("{in}", in_arg).replace("{out}", str(out_path)) for part in tokens]
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Converting {ext} timed out after {timeout_s}s.") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
            raise RuntimeError(f"The {ext} could not be converted to text: {err}")
        if not out_path.is_file():
            raise RuntimeError(f"The {ext} converter did not write {out_path.name}.")
        return out_path.read_bytes(), f"{stem}.md"


def load_bundle(path: str, data: bytes) -> Bundle:
    if needs_conversion(path, data):
        data, path = convert_to_markdown(path, data=data)
    stripped = data.lstrip()
    if path.endswith(".json") or stripped.startswith(b"{") or stripped.startswith(b"["):
        return parse_json_bundle(data)
    return parse_markdown(data.decode("utf-8"), _filename_title(path))


def _filename_title(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "." in name:
        name = name.rsplit(".", 1)[0]
    return name.replace("_", " ").replace("-", " ")
