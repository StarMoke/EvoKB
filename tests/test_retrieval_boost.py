"""检索增强单测：BM25、RRF 融合、相邻小节扩展、语料级回归

前三个是纯函数/纯逻辑，不联网不碰真实数据；
最后一个（test_*_corpus）用真实库跑，属于 Day 9 缺陷 A / B 的回归用例，
库不存在时自动跳过（CI / 新环境不会红）。
"""

from __future__ import annotations

import pytest

from app.index.lexical import BM25, rrf_fuse, tokenize

# ---------- 分词 ----------


def test_tokenize_cjk_bigram():
    assert "差旅" in tokenize("差旅费")
    assert "旅费" in tokenize("差旅费")


def test_tokenize_keeps_numbers_and_alnum():
    tokens = tokenize("报销 8000 元，走 OA 系统")
    assert "8000" in tokens
    assert "oa" in tokens


def test_tokenize_ignores_punctuation():
    assert tokenize("、，。！？（）") == []


# ---------- BM25 ----------


def _docs():
    return [
        ("c1", "差旅费报销审批：5000–20000 元由部门总监审批，20000 元以上由总经理审批"),
        ("c2", "员工级住宿标准为 500 元/晚"),
        ("c3", "年假天数按工龄划分"),
    ]


def test_bm25_finds_numeric_table_section():
    """缺陷 A 的核心：数字/表格类问题，词面检索必须能命中"""
    bm25 = BM25().fit(_docs())
    ranked = [doc_id for doc_id, _ in bm25.score("差旅费要报销 8000 元，审批走哪一级")]
    assert ranked[0] == "c1"


def test_bm25_returns_empty_for_no_overlap():
    bm25 = BM25().fit(_docs())
    assert bm25.score("期权行权价") == []


def test_bm25_empty_corpus_is_safe():
    assert BM25().fit([]).score("任意") == []


# ---------- RRF ----------


def test_rrf_prefers_doc_in_both_lists():
    fused = rrf_fuse([["a", "b", "c"], ["c", "d"]])
    assert fused[0][0] == "c"


def test_rrf_handles_single_list():
    assert [d for d, _ in rrf_fuse([["x", "y"]])] == ["x", "y"]


# ---------- 相邻小节扩展（缺陷 B） ----------


class _FakeChunk:
    def __init__(self, cid, doc_id, seq, header, content):
        self.id = cid
        self.document_id = doc_id
        self.sequence = seq
        self.header_path = header
        self.content = content
        self.status = "active"


@pytest.fixture
def fake_db(monkeypatch):
    """把 _attach_neighbors 用到的 SessionLocal 换成返回固定 chunk 的假会话"""
    from app.index import vector_store as vs

    class _Query:
        def __init__(self, rows):
            self.rows = rows

        def filter(self, *_a, **_k):
            return self

        def order_by(self, *_a, **_k):
            return self

        def all(self):
            return self.rows

    class _Session:
        def query(self, *_a, **_k):
            return _Query(
                [
                    _FakeChunk("c1", "d1", 0, "第四章 > 4.1 主条款", "经济补偿金 = 月薪 × 工龄"),
                    _FakeChunk("c2", "d1", 1, "第四章 > 4.2 上限", "最高不超过 12 个月"),
                ]
            )

        def close(self):
            pass

    monkeypatch.setattr(vs, "SessionLocal", lambda: _Session())


def test_attach_neighbors_pulls_adjacent_section(fake_db):
    from app.index.vector_store import VectorStore

    store = object.__new__(VectorStore)
    results = [
        {
            "id": "c1",
            "content": "经济补偿金 = 月薪 × 工龄",
            "metadata": {"document_id": "d1", "sequence": 0},
            "header_path": "第四章 > 4.1 主条款",
            "source": "document",
        }
    ]
    store._attach_neighbors(results, limit=3)
    neighbors = results[0]["neighbors"]
    assert [n["chunk_id"] for n in neighbors] == ["c2"]  # 不包含自己
    assert "12 个月" in neighbors[0]["content"]


def test_attach_neighbors_skips_without_sequence(fake_db):
    from app.index.vector_store import VectorStore

    store = object.__new__(VectorStore)
    results = [{"id": "c1", "content": "x", "metadata": {}, "source": "document"}]
    store._attach_neighbors(results, limit=3)
    assert results[0]["neighbors"] == []


# 语料级回归（缺陷 A / B）见 scripts/check_retrieval_boost.py——
# 它跑在真实开发库上，而 tests/ 里的 conftest 会把库指向临时目录（隔离），
# 所以这类校验放在脚本里，不进单测。
