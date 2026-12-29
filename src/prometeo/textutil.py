"""Slugify, quote normalization, chunking, and ROUGE-L."""

from __future__ import annotations

import hashlib
import re
import unicodedata

CONCEPT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{2,64}$")
CHUNK_LIMIT = 6_000
ANGLE_LABELS = {"mechanism", "contrast", "failure", "analogy", "transfer"}
FORK_LINE = "Want to keep going deeper, or mark this bite done?"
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


_STOPWORDS = frozenset(
    {
        "about", "above", "across", "after", "again", "against", "allows", "almost", "along",
        "already", "always", "among", "another", "around", "because", "becomes", "before",
        "being", "below", "between", "beyond", "cannot", "changes", "comes", "could", "creates",
        "during", "either", "enough", "every", "example", "explains", "first", "found", "given",
        "having", "hence", "however", "ideas", "instead", "into", "keeps", "known", "large",
        "later", "leads", "least", "makes", "means", "might", "never", "often", "other",
        "otherwise", "place", "point", "rather", "really", "same", "second", "seems", "several",
        "should", "shows", "since", "small", "something", "still", "takes", "their", "there",
        "these", "thing", "things", "think", "those", "though", "three", "through", "together",
        "under", "until", "using", "usually", "very", "wants", "where", "which", "while",
        "whose", "within", "without", "works", "would",
    }
)
_BACKTICK_RE = re.compile(r"`([^`\n]{2,45})`")
_TECH_TOKEN_RE = re.compile(
    r"\b(?:[A-Z]{2,}[A-Za-z0-9\-/]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z]+(?:-[A-Za-z0-9]+)+|[A-Za-z]+_[A-Za-z0-9_]+|[A-Z]\d+[A-Za-z]*)\b"
)
_CAP_PHRASE_RE = re.compile(r"(?<!^)(?<!\. )(?<!\n)\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,3})\b")


def brief_description(text: str, limit: int = 160) -> str:
    """Short single-line recall summary (first sentence or clipped text)."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    if len(clean) <= limit:
        return clean
    sentence_end = re.search(r"^(.{15,}?[.!?])(?:\s|$)", clean)
    if sentence_end and len(sentence_end.group(1)) <= limit:
        return sentence_end.group(1)
    cut = clean[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:")
    return f"{cut or clean[: limit - 1]}…"


def extract_key_terms(
    node: dict | None,
    delivered_messages: list[str] | None = None,
    *,
    limit: int = 25,
) -> list[str]:
    """Extract high-signal domain terms, acronyms, and technical phrases for STT context."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        candidate = re.sub(r"\s+", " ", str(raw or "")).strip(" .,;:()[]{}\"'`")
        if not candidate or len(candidate) < 2 or len(candidate) > 45:
            return
        if candidate.isdigit():
            return
        low = candidate.lower()
        if low in _STOPWORDS or low in seen:
            return
        seen.add(low)
        terms.append(candidate)

    texts: list[str] = []
    if isinstance(node, dict):
        title = str(node.get("title") or "").strip()
        if title:
            add(title)
            texts.append(title)
        key = str(node.get("concept_key") or "").strip()
        if key:
            spaced = key.replace("_", " ").strip()
            if spaced.lower() != title.lower():
                add(spaced)
        principle = str(node.get("principle") or "").strip()
        if principle:
            texts.append(principle)
        for ctx in node.get("supporting_context") or []:
            if isinstance(ctx, str) and ctx.strip():
                texts.append(ctx)
        for ex in node.get("examples") or []:
            if isinstance(ex, dict):
                for field in ("title", "setup", "walkthrough"):
                    val = ex.get(field)
                    if isinstance(val, str) and val.strip():
                        texts.append(val)
        for ang in node.get("angles") or []:
            if isinstance(ang, dict) and isinstance(ang.get("body"), str):
                texts.append(ang["body"])
        for span in node.get("source_spans") or []:
            if isinstance(span, dict) and span.get("label"):
                label = str(span["label"]).strip()
                if len(label) <= 45:
                    add(label)

    for msg in delivered_messages or []:
        if isinstance(msg, str) and msg.strip():
            texts.append(msg[:2_000])

    # 1. Backtick-quoted technical terms.
    for chunk in texts:
        for match in _BACKTICK_RE.findall(chunk):
            if "/prometeo_" not in match:
                add(match)
            if len(terms) >= limit:
                return terms

    # 2. Acronyms, camelCase, hyphenated compounds, snake_case, and alphanumeric tokens (e.g. L2, 3D).
    for chunk in texts:
        for match in _TECH_TOKEN_RE.findall(chunk):
            if not match.startswith("/"):
                add(match)
            if len(terms) >= limit:
                return terms

    # 3. Mid-sentence capitalized multi-word domain phrases.
    for chunk in texts:
        for match in _CAP_PHRASE_RE.findall(chunk):
            add(match)
            if len(terms) >= limit:
                return terms

    # 4. Fill remaining slots with distinctive vocabulary from title and principle.
    if isinstance(node, dict):
        priority_text = f"{node.get('title') or ''} {node.get('principle') or ''}"
        for tok in re.findall(r"[A-Za-z][A-Za-z0-9\-]{4,}", priority_text):
            add(tok)
            if len(terms) >= limit:
                break

    return terms[:limit]
