"""Slugify, quote normalization, chunking, and ROUGE-L."""

from __future__ import annotations

import hashlib
import re
import unicodedata

CONCEPT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{2,64}$")
CHUNK_LIMIT = 6_000
ANGLE_LABELS = {"mechanism", "contrast", "failure", "analogy", "transfer"}
FORK_LINE = "Want to keep going deeper, or start the knowledge check?"
END_QUESTION = "Another bite in this session, or wrap this session up for the day?"


def slugify(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).lower()
    slug = re.sub(r"[^a-z0-9]+", "_", folded).strip("_")
    return slug


def concept_key(raw: str) -> str | None:
    slug = slugify(raw)
    if len(slug) > 65:
        slug = slug[:65].rstrip("_")
    if CONCEPT_KEY_RE.fullmatch(slug):
        return slug
    return None


def item_id_base(title: str) -> str:
    slug = slugify(title) or "item"
    return slug[:32].rstrip("_") or "item"


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_match(text: str) -> str:
    """NFKC, fold curly quotes and dashes, drop punctuation, collapse space, lowercase."""
    value = unicodedata.normalize("NFKC", text)
    value = (
        value.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2212", "-")
    )
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value).strip().lower()
    return value


def word_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _lcs_length(a: list[str], b: list[str]) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for token in a:
        cur = [0]
        for j, other in enumerate(b, start=1):
            if token == other:
                cur.append(prev[j - 1] + 1)
            else:
                cur.append(max(prev[j], cur[-1]))
        prev = cur
    return prev[-1]


def rouge_l_f1(hypothesis: str, reference: str) -> float:
    hyp = word_tokens(hypothesis)
    ref = word_tokens(reference)
    if not hyp or not ref:
        return 0.0
    match = _lcs_length(hyp, ref)
    precision = match / len(hyp)
    recall = match / len(ref)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def chunk_text(text: str, limit: int = CHUNK_LIMIT) -> list[str]:
    """Split on paragraph boundaries. A longer paragraph is split hard."""
    if text == "":
        return [""]
    paragraphs = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        pieces = [paragraph[i : i + limit] for i in range(0, len(paragraph), limit)] or [""]
        for piece in pieces:
            candidate = piece if not current else f"{current}\n\n{piece}"
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = piece
    if current or not chunks:
        chunks.append(current)
    return chunks


def principle_is_trivial(principle: str, title: str) -> bool:
    text = principle.strip()
    if not text:
        return True
    if normalize_match(text) == normalize_match(title):
        return True
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", text):
        return True
    if re.fullmatch(r"\[?\d+\]?", text):
        return True
    if re.fullmatch(r"(?:[\w.]+\s+){0,6}et al\.?,?\s*\(?\d{4}\)?", text):
        return True
    if re.fullmatch(r"[A-Za-z_][\w .\-]*\s*[=:]\s*[-+]?\d+(?:\.\d+)?%?", text):
        return True
    if re.fullmatch(r"[A-Za-z][\w\-]*", text):
        return True
    return False
