"""引用标记解析：兼容全角括号、多编号、区间；年份和非引用的方括号不能误判

背景：模型常写成 【1】 或 [1,2]，旧正则只认 [1]，这类回答会被当成「没有引用」而误判成缺口。
纯函数，不需要 LLM 和向量库。
"""

import pytest

from app.rag.qa import extract_citation_indices, judge_gap, parse_citations

DOCS = {"d1": "HR-2024-001-差旅管理制度v1.md"}


def _results(n=5):
    return [
        {"id": f"c{i}", "content": f"片段{i}", "similarity": 0.8, "header_path": f"第{i}章",
         "metadata": {"document_id": "d1"}, "source": "document"}
        for i in range(1, n + 1)
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 基本写法
        ("结论 [1]", [1]),
        ("结论 [1][2]", [1, 2]),
        # 全角括号
        ("结论【1】", [1]),
        ("结论［2］", [2]),
        ("结论【1】【3】", [1, 3]),
        # 多编号：各种分隔符与空白
        ("[1,2]", [1, 2]),
        ("[1, 2]", [1, 2]),
        ("[1，2]", [1, 2]),
        ("[1、2]", [1, 2]),
        ("[1;3]", [1, 3]),
        ("【1，2，3】", [1, 2, 3]),
        # 区间
        ("[1-3]", [1, 2, 3]),
        ("[1–3]", [1, 2, 3]),  # en dash
        ("[1~3]", [1, 2, 3]),
        ("[1 - 3]", [1, 2, 3]),
        ("[1,3-5]", [1, 3, 4, 5]),
        # 顺序按首次出现，去重
        ("先 [2] 再 [1] 又 [2]", [2, 1]),
        ("[1,2] 和 [2,3]", [1, 2, 3]),
    ],
)
def test_extract_valid_citations(text, expected):
    assert extract_citation_indices(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "没有任何引用",
        "[2024]",  # 年份不是引用（编号限 1–3 位）
        "[2024-2026]",
        "2024 年 [规定] 如下",
        "[abc]",
        "[1年]",
        "[状态:完整]",
        "[3-1]",  # 倒序区间无意义
        "[1-99]",  # 夸张区间不当作引用
        "[]",
        "[,]",
    ],
)
def test_extract_ignores_non_citations(text):
    assert extract_citation_indices(text) == []


def test_extract_handles_none():
    assert extract_citation_indices(None) == []


def test_parse_citations_full_width_brackets():
    cites = parse_citations("住宿标准 500 元【1】", _results(), DOCS)
    assert [c["chunk_id"] for c in cites] == ["c1"]


def test_parse_citations_list_and_range_map_to_chunks_in_order():
    cites = parse_citations("综合 [3,1]，另见 [4-5]", _results(), DOCS)
    assert [c["chunk_id"] for c in cites] == ["c3", "c1", "c4", "c5"]
    assert [c["ref"] for c in cites] == [3, 1, 4, 5]


def test_parse_citations_drops_out_of_range_inside_a_list():
    cites = parse_citations("[2,9]", _results(3), DOCS)
    assert [c["chunk_id"] for c in cites] == ["c2"]


def test_regression_full_width_citation_is_not_a_gap():
    """回归：旧正则不认【1】，一条有引用的好回答会被判成缺口"""
    answer = "住宿标准为 500 元【1】"
    citations = parse_citations(answer, _results(), DOCS)
    assert citations
    assert judge_gap(answer, citations) is False


def test_regression_multi_citation_is_not_a_gap():
    answer = "差旅费 10 个工作日内报销 [1,2]"
    citations = parse_citations(answer, _results(), DOCS)
    assert len(citations) == 2
    assert judge_gap(answer, citations) is False
