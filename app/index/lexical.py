"""BM25 词面检索（本地、零外部依赖）

为什么需要它（Day 9 缺陷 A）：
    问「差旅费要报销 8000 元，审批走哪一级？」，纯向量检索的 top-5 全是
    「差旅费 / 报销 / 金额」这类词面相近的小节，真正含审批分档表的
    「HR-2024-001 §6.3 审批权限」一条都没进来。向量擅长语义、不擅长
    「数字 + 表格 + 术语原词」的精确匹配，所以补一路词面召回。

分词策略：
    不引入 jieba（新依赖 = 新风险，且实验要可复现）。中文用**字符 bigram**，
    英文/数字用整词。bigram 对中文检索的召回已经够用，且完全确定性。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, List, Tuple

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ALNUM_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._%\-]*")


def tokenize(text: str) -> List[str]:
    """中文字符 bigram + 英文数字整词。"""
    text = (text or "").lower()
    tokens = _ALNUM_RE.findall(text)
    cjk = "".join(_CJK_RE.findall(text))
    if len(cjk) == 1:
        tokens.append(cjk)
    tokens.extend(cjk[i : i + 2] for i in range(len(cjk) - 1))
    return tokens


class BM25:
    """标准 Okapi BM25，内存实现。语料规模（百级 chunk）下毫秒级。"""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self._doc_ids: List[str] = []
        self._doc_len: List[int] = []
        self._term_freqs: List[Counter] = []
        self._df: Counter = Counter()
        self._avg_len: float = 0.0
        self._n: int = 0

    def fit(self, docs: List[Tuple[str, str]]) -> "BM25":
        """docs: [(chunk_id, text), ...]"""
        self._doc_ids = [d[0] for d in docs]
        self._term_freqs = []
        self._doc_len = []
        self._df = Counter()

        for _, text in docs:
            tf = Counter(tokenize(text))
            self._term_freqs.append(tf)
            self._doc_len.append(sum(tf.values()))
            for term in tf:
                self._df[term] += 1

        self._n = len(docs)
        self._avg_len = (sum(self._doc_len) / self._n) if self._n else 0.0
        return self

    def _idf(self, term: str) -> float:
        # Lucene 风格 idf，保证非负
        df = self._df.get(term, 0)
        return math.log(1 + (self._n - df + 0.5) / (df + 0.5))

    def score(self, query: str) -> List[Tuple[str, float]]:
        """返回 [(chunk_id, score)]，按分数降序，过滤掉 0 分。"""
        if not self._n:
            return []

        q_terms = Counter(tokenize(query))
        scored: List[Tuple[str, float]] = []

        for i, doc_id in enumerate(self._doc_ids):
            tf = self._term_freqs[i]
            dl = self._doc_len[i] or 1
            total = 0.0
            for term, qf in q_terms.items():
                f = tf.get(term)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * dl / (self._avg_len or 1))
                total += self._idf(term) * (f * (self.k1 + 1) / denom) * qf
            if total > 0:
                scored.append((doc_id, total))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored


def rrf_fuse(
    ranked_lists: List[List[str]],
    k: int = 60,
) -> List[Tuple[str, float]]:
    """Reciprocal Rank Fusion：把多路召回的排名融合成一个排名。

    RRF 只用「第几名」，不用原始分数量纲，所以向量相似度（0~1）和
    BM25 分数（0~几十）可以直接混，不用归一化。
    """
    scores: Dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, doc_id in enumerate(ranked, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)
