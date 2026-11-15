"""缺口判定单测：judge_gap / parse_status / resolve_status 都是纯函数，不需要 LLM 和向量库

核心口径：
- 引用是唯一硬性依据，confidence 不参与裁决
- 只有「完整」回答才不算缺口；「部分」「无」都算缺口（用户没拿到完整答案 = 知识库缺东西）
- 模型在第一行自报状态，以它为准；没有标记时用「资料中没有……」等说法兜底
"""

import pytest

from app.rag.qa import (
    STATUS_FULL,
    STATUS_NONE,
    STATUS_PARTIAL,
    judge_gap,
    parse_status,
    resolve_status,
)

CITES = [
    {
        "ref": 1,
        "chunk_id": "c1",
        "doc_name": "HR-2024-001",
        "header_path": "第四章",
        "source": "document",
    }
]


# ---------- 原有口径（无状态标记时必须保持不变） ----------


def test_explicit_no_answer_is_gap():
    assert judge_gap("我不知道", []) is True


def test_no_answer_with_citations_still_gap():
    assert judge_gap("我不知道，资料中没有相关内容。", CITES) is True


def test_no_citation_is_gap_even_if_conf_high():
    # 这是评审捉到的 case：模型漏标引用，但相似度很高（conf=82）
    assert judge_gap("住宿标准是 500 元。", []) is True


def test_answer_with_citation_is_not_gap():
    assert judge_gap("住宿标准是 500 元 [1]。", CITES) is False


def test_empty_answer_is_gap():
    assert judge_gap("", []) is True


# ---------- 状态标记解析 ----------


@pytest.mark.parametrize(
    ("raw", "status", "answer"),
    [
        ("[状态:完整]\n住宿标准 500 元 [1]", STATUS_FULL, "住宿标准 500 元 [1]"),
        ("[状态:部分]\n先答一部分 [1]", STATUS_PARTIAL, "先答一部分 [1]"),
        ("[状态:无]\n我不知道", STATUS_NONE, "我不知道"),
        # 全角括号 / 全角冒号 / 多余空白
        ("【状态：部分】 先给结论 [1]", STATUS_PARTIAL, "先给结论 [1]"),
        ("  [ 状态 : 完整 ]\n\n答案 [1]", STATUS_FULL, "答案 [1]"),
    ],
)
def test_parse_status_extracts_and_strips_tag(raw, status, answer):
    assert parse_status(raw) == (status, answer)


def test_parse_status_without_tag_returns_none():
    assert parse_status("住宿标准 500 元 [1]") == (None, "住宿标准 500 元 [1]")


def test_parse_status_ignores_tag_not_on_first_line():
    # 只认开头的标记，正文里碰巧出现类似文字不能被当成状态
    raw = "住宿标准 500 元 [1]\n[状态:无]"
    assert parse_status(raw) == (None, raw)


def test_parse_status_unknown_label_not_parsed():
    assert parse_status("[状态:大概]\n答案")[0] is None


def test_parse_status_empty():
    assert parse_status("") == (None, "")


# ---------- 状态裁决 ----------


@pytest.mark.parametrize(
    ("claimed", "answer", "citations", "expected"),
    [
        # 模型自报且与答案一致
        (STATUS_FULL, "住宿标准 500 元 [1]", CITES, STATUS_FULL),
        (STATUS_PARTIAL, "能确定的部分 [1]", CITES, STATUS_PARTIAL),
        (STATUS_NONE, "资料里的相关内容并非所问 [1]", CITES, STATUS_NONE),
        # 自报「完整」，答案里自己写了「资料中没有……」→ 自相矛盾，按部分处理
        (STATUS_FULL, "按规定提交 [1]。资料中没有明确时限。", CITES, STATUS_PARTIAL),
        # 没有引用 → 无论自报什么都是 none
        (STATUS_FULL, "住宿标准 500 元", [], STATUS_NONE),
        (STATUS_PARTIAL, "能确定的部分", [], STATUS_NONE),
        # 答案含「我不知道」→ none（哪怕自报完整）
        (STATUS_FULL, "我不知道 [1]", CITES, STATUS_NONE),
        # 没有自报：靠答案里的说法兜底
        (None, "住宿标准 500 元 [1]", CITES, STATUS_FULL),
        (None, "迟到 30 分钟以内记录 [1]。资料未规定迟到 10 分钟扣工资。", CITES, STATUS_PARTIAL),
        (None, "我不知道", CITES, STATUS_NONE),
        (None, "", [], STATUS_NONE),
    ],
)
def test_resolve_status(claimed, answer, citations, expected):
    assert resolve_status(claimed, answer, citations) == expected


def test_real_failure_case_partial_answer_is_gap():
    """回归：『每月交通补贴是多少』得到『资料中没有……』却因带引用被判成非缺口

    这是复查时用真实问答捉到的 case（修复前 is_gap=False）。
    """
    answer = "资料中没有“每月交通补贴”这一项。相关内容为：月度市内交通累计不超过 500 元 [1]"
    assert judge_gap(answer, CITES) is True  # 没有状态标记，靠兜底
    assert judge_gap(answer, CITES, status=STATUS_PARTIAL) is True  # 有标记


def test_partial_is_gap_but_distinguishable_from_none():
    assert judge_gap("先给结论 [1]", CITES, status=STATUS_PARTIAL) is True
    assert resolve_status(STATUS_PARTIAL, "先给结论 [1]", CITES) != STATUS_NONE


def test_full_answer_with_tag_is_not_gap():
    assert judge_gap("住宿标准 500 元 [1]", CITES, status=STATUS_FULL) is False
