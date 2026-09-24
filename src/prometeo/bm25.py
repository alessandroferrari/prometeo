"""Lexical ranking for Cartographer vocabulary. Never decides what is known."""

from __future__ import annotations

from rank_bm25 import BM25Okapi

from prometeo.textutil import word_tokens


def top_keys(query: str, documents: list[tuple[str, str]], limit: int) -> list[str]:
    """Return up to `limit` keys whose document scores above zero against `query`."""
    if not documents or limit <= 0:
        return []
    tokenized = [word_tokens(text) or [" "] for _key, text in documents]
    query_tokens = word_tokens(query)
    scores = BM25Okapi(tokenized).get_scores(query_tokens)
    query_set = set(query_tokens)
    # rank_bm25's IDF is negative when a term is in every document, so a real
    # overlap can score below zero. Drop only documents that share no token.
    ranked = sorted(
        (
            (score, key)
            for score, (key, text) in zip(scores, documents)
            if query_set & set(word_tokens(text))
        ),
        key=lambda item: (-item[0], item[1]),
    )
    return [key for _score, key in ranked[:limit]]
