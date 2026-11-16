"""检索增强单测：BM25、RRF 融合（均不连库、不调 LLM）

关于「邻段扩展」：曾实现，Day 10 用 scripts/judge_defect_b.py 实测
7 个问法救援 0 例、学习集 40 题 0 题判定变化，已删除。见 ADR 0004。
"""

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


def test_bm25_ranks_header_terms():
    """索引字段包含 header_path / 文档名时，裸表格 chunk 也能靠章节名被召回"""
    docs = [
        ("c1", "差旅管理制度 第六章 报销流程 > 6.3 审批权限 | 5000 元以内 | 直属上级"),
        ("c2", "差旅管理制度 第五章 餐饮与其他补贴 > 5.1 餐饮补贴 | 100 元/天"),
    ]
    ranked = [d for d, _ in BM25().fit(docs).score("审批权限")]
    assert ranked[0] == "c1"


# ---------- RRF ----------


def test_rrf_prefers_doc_in_both_lists():
    fused = rrf_fuse([["a", "b", "c"], ["c", "d"]])
    assert fused[0][0] == "c"


def test_rrf_handles_single_list():
    assert [d for d, _ in rrf_fuse([["x", "y"]])] == ["x", "y"]


def test_rrf_ignores_score_scale():
    """RRF 只看名次，所以两路量纲不同也能融合"""
    fused = rrf_fuse([["vec_best", "x"], ["bm25_best", "x"]])
    assert fused[0][0] == "x"
