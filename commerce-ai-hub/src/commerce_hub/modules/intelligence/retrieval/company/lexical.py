"""Local BM25 statistics over the caller's visible corpus, and equal-weight RRF."""
import math
import re
import unicodedata
from collections import Counter
from .types import SearchHit


def tokenize(text: str) -> list[str]:
    text = unicodedata.normalize('NFKC', text).casefold()
    tokens = re.findall(r'[a-z0-9_]+(?:-[a-z0-9_]+)*', text)
    for run in re.findall(r'[\u4e00-\u9fff]+', text):
        tokens.extend(run)
        tokens.extend(run[i:i+2] for i in range(len(run)-1))
    return tokens


def bm25(query: str, documents: dict[str, str], *, limit: int = 20) -> list[SearchHit]:
    query_terms = set(tokenize(query))
    if not documents or not query_terms:
        return []
    counts = {key: Counter(tokenize(text)) for key, text in documents.items()}
    lengths = {key: sum(count.values()) for key, count in counts.items()}
    average = sum(lengths.values()) / len(counts) or 1
    frequency = Counter(term for count in counts.values() for term in count)
    result = []
    for key, count in counts.items():
        score = 0.0
        for term in query_terms & count.keys():
            tf = count[term]
            idf = math.log(1 + (len(counts) - frequency[term] + 0.5) / (frequency[term] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * lengths[key] / average))
        if score > 0:
            result.append(SearchHit(key, '', score, 'BM25'))
    return sorted(result, key=lambda h: (-h.score, h.chunk_id))[:limit]


def rrf(keyword: list[SearchHit], vector: list[SearchHit], *, limit: int = 5) -> list[SearchHit]:
    scores: dict[str, float] = {}
    sections = {}
    for channel in (keyword, vector):
        seen = set()
        for rank, hit in enumerate(channel, 1):
            if hit.chunk_id in seen:
                continue
            seen.add(hit.chunk_id)
            sections[hit.chunk_id] = hit.section_id
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0) + 1 / (60 + rank)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))[:limit]
    return [SearchHit(key, sections[key], scores[key], 'RRF') for key in ordered]
