"""BM25 search over short articles, with Arabic normalisation. Small on purpose: no dependencies."""

from __future__ import annotations

import math
from collections import Counter

from ..core.text import tokens


class KnowledgeBase:
    def __init__(self, articles: list[dict], k1: float = 1.5, b: float = 0.75):
        self.articles = articles
        # keywords: extra search words (other phrasings, English) that are indexed but never shown
        self.docs = [tokens(a["title"] + " " + a["title"] + " " + a.get("keywords", "") + " " + a["text"]) for a in articles]
        self.df = Counter(t for d in self.docs for t in set(d))
        self.avg = sum(map(len, self.docs)) / max(1, len(self.docs))
        self.k1, self.b, self.n = k1, b, len(self.docs)

    def search(self, query: str, k: int = 3) -> list[dict]:
        q = tokens(query)
        scored = []
        for i, d in enumerate(self.docs):
            tf, s = Counter(d), 0.0
            for t in q:
                if t in tf:
                    idf = math.log(1 + (self.n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                    s += idf * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * len(d) / self.avg))
            scored.append((s, i))
        scored.sort(reverse=True)
        return [{"id": self.articles[i]["id"], "title": self.articles[i]["title"], "text": self.articles[i]["text"]}
                for s, i in scored[:k] if s > 0]
