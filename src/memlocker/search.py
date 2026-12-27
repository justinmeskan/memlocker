"""BM25 keyword ranking, in memory.

There is deliberately no search index on disk: an index would leak the words in your memories.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping

_WORD = re.compile(r"\w+")
_K1 = 1.2
_B = 0.75


def tokenize(text: str) -> Counter[str]:
    return Counter(_WORD.findall(text.casefold()))


def _frequency(term: str, words: Counter[str]) -> float:
    exact = words[term]
    if exact:
        return float(exact)
    # Partial credit: "deploy" finds "deployment" and "deployments" finds "deploy".
    if len(term) >= 3 and any(
        word.startswith(term) or (len(word) >= 4 and term.startswith(word)) for word in words
    ):
        return 0.5
    # Languages written without spaces arrive as one long "word", so look inside it.
    if not term.isascii() and any(term in word for word in words):
        return 0.5
    return 0.0


def rank(query: str, documents: Mapping[str, Counter[str]]) -> list[tuple[str, float]]:
    """Return (id, score) for matching documents, best first."""
    terms = list(tokenize(query))
    if not terms or not documents:
        return []
    lengths = {doc_id: words.total() for doc_id, words in documents.items()}
    average = sum(lengths.values()) / len(lengths) or 1.0
    scores: dict[str, float] = {}
    for term in terms:
        hits = {d: f for d, words in documents.items() if (f := _frequency(term, words))}
        rarity = math.log(1 + (len(documents) - len(hits) + 0.5) / (len(hits) + 0.5))
        for doc_id, freq in hits.items():
            norm = freq + _K1 * (1 - _B + _B * lengths[doc_id] / average)
            scores[doc_id] = scores.get(doc_id, 0.0) + rarity * freq * (_K1 + 1) / norm
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
