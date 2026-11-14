"""引用解析单测：纯函数，不需要 LLM 和向量库"""

from app.rag.qa import parse_citations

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
