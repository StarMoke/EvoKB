"""缺口判定单测：judge_gap 是纯函数，不需要 LLM 和向量库

核心口径：引用是唯一硬性依据，confidence 不参与裁决。
"""

from app.rag.qa import judge_gap

CITES = [
    {
        "ref": 1,
        "chunk_id": "c1",
        "doc_name": "HR-2024-001",
        "header_path": "第四章",
        "source": "document",
    }
]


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
