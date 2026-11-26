"""引用解析单测：纯函数，不需要 LLM 和向量库"""

from app.rag.qa import RAGEngine, parse_citations

DOCS = {"d1": "HR-2024-001-差旅管理制度v1.md", "d2": "FIN-2024-001-费用报销管理制度v1.md"}

def _results():
    return [
        {"id": "c1", "content": "住宿标准 500 元", "similarity": 0.8,
         "header_path": "第四章 住宿标准", "metadata": {"document_id": "d1"}, "source": "document"},
        {"id": "c2", "content": "交通标准 200 元", "similarity": 0.7,
         "header_path": "第三章 交通", "metadata": {"document_id": "d1"}, "source": "document"},
        {"id": "c3", "content": "餐补 100 元", "similarity": 0.6,
         "header_path": "第五章 餐补", "metadata": {"document_id": "d2"}, "source": "document"},
    ]

def test_parse_single_citation():
    cites = parse_citations("住宿标准是 500 元 [1]", _results(), DOCS)
    assert len(cites) == 1
    assert cites[0]["chunk_id"] == "c1"
    assert cites[0]["header_path"] == "第四章 住宿标准"
    assert cites[0]["doc_name"].startswith("HR-2024-001")

def test_parse_multiple_citations_in_order():
    cites = parse_citations("住宿 500 元 [1]，交通 200 元 [2]", _results(), DOCS)
    assert [c["chunk_id"] for c in cites] == ["c1", "c2"]

def test_parse_dedups_repeated_citation():
    assert len(parse_citations("住宿 500 元 [1]，注意 [1]", _results(), DOCS)) == 1

def test_parse_ignores_out_of_range():
    assert parse_citations("见 [9]", _results(), DOCS) == []

def test_parse_no_citation_returns_empty():
    assert parse_citations("我不知道", _results(), DOCS) == []

def test_parse_snippet_truncated():
    results = _results()
    results[0]["content"] = "x" * 500
    cites = parse_citations("[1]", results, DOCS)
    assert len(cites[0]["snippet"]) <= 203


# ---------- 经验引用（Day 27）----------


def _experience_result():
    return {
        "id": "exp-1",
        "content": "一元城市员工级住宿标准为 600 元每晚",
        "similarity": 0.85,
        "header_path": "",
        "metadata": {
            "type": "experience",
            "experience_id": "exp-1-abcdef",
            "verified_by": "alice",
            "verified_at": "2026-11-25T10:00:00+00:00",
            "needs_review": False,
        },
        "source": "experience",
    }


def test_experience_citation_carries_reviewer_info():
    """§4.1：经验引用要能显示「经验 #id / 审核人 / 时间」。"""
    cites = parse_citations("以经验为准 [1]", [_experience_result()], DOCS)

    assert cites[0]["source"] == "experience"
    assert cites[0]["doc_name"] == "已验证经验"
    assert cites[0]["experience_id"] == "exp-1-abcdef"
    assert cites[0]["verified_by"] == "alice"
    assert cites[0]["verified_at"] == "2026-11-25T10:00:00+00:00"
    assert cites[0]["needs_review"] is False


def test_document_citation_has_no_experience_fields():
    """文档引用不能凭空带上经验字段（否则界面会显示「经验 #None」）。"""
    cite = parse_citations("[1]", _results(), DOCS)[0]
    assert cite["experience_id"] is None
    assert cite["verified_by"] is None
    assert cite["needs_review"] is False


def test_render_hit_marks_experience_source():
    """prompt 里经验与文档必须长得不一样：否则模型分不出来，冲突规则就无从执行。"""
    engine = RAGEngine.__new__(RAGEngine)      # 不需要真的初始化

    rendered = engine._render_hit(1, _experience_result(), DOCS)
    assert "已验证经验 #exp-1-ab" in rendered
    assert "审核人 alice" in rendered
    assert "未知文档" not in rendered

    doc_rendered = engine._render_hit(2, _results()[0], DOCS)
    assert doc_rendered.startswith("[2] 《HR-2024-001")
    assert "已验证经验" not in doc_rendered


def test_render_hit_flags_needs_review_experience():
    """待复核的经验在 prompt 里必须带标记，否则模型会当成可靠依据。"""
    engine = RAGEngine.__new__(RAGEngine)
    result = _experience_result()
    result["metadata"]["needs_review"] = True

    assert "（待复核）" in engine._render_hit(1, result, DOCS)
