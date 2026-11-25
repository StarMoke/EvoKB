"""qa_records 必须保存全部 top-k 检索结果（不只是被引用的）

Day 14 的 related_chunks 取自这里：用户纠正的是「这次问答检索到的片段」（设计文档 §4.3）。
用假向量库 + 假 LLM + 临时数据库，不联网、不碰真实数据。
"""

import json

import pytest
from langchain_core.globals import set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, QARecord
from app.rag import qa as qa_module
from app.rag.qa import RAGEngine, summarize_retrieved


def _hits():
    return [
        {"id": f"c{i}", "content": f"片段{i}", "similarity": 0.9 - i * 0.1,
         "header_path": f"第{i}章", "metadata": {"document_id": "d1"}, "source": "document"}
        for i in range(1, 4)
    ]


class FakeStore:
    def __init__(self, hits):
        self.hits = hits

    def search(self, kb_id, question, top_k=5, **kwargs):
        return self.hits[:top_k]


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    set_llm_cache(None)  # 假模型不走缓存
    engine = create_engine(f"sqlite:///{tmp_path / 'qa.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(qa_module, "SessionLocal", factory)
    return factory


def _engine(hits, answer):
    engine = RAGEngine.__new__(RAGEngine)  # 跳过 __init__，不加载真实模型
    engine.vector_store = FakeStore(hits)
    engine.llm = FakeListChatModel(responses=[answer])
    return engine


def _saved(factory):
    db = factory()
    try:
        rows = db.query(QARecord).all()
        assert len(rows) == 1
        return rows[0], json.loads(rows[0].retrieved_chunks)
    finally:
        db.close()


def test_summarize_retrieved_keeps_rank_and_ids():
    out = summarize_retrieved(_hits())
    assert [r["chunk_id"] for r in out] == ["c1", "c2", "c3"]
    assert [r["rank"] for r in out] == [1, 2, 3]
    assert "content" not in out[0]  # 正文不重复存


def test_all_topk_saved_even_if_only_one_cited(session_factory):
    _engine(_hits(), "住宿标准是 500 元 [1]").ask("kb1", "住宿标准？", top_k=3)

    record, payload = _saved(session_factory)
    assert [c["chunk_id"] for c in payload["citations"]] == ["c1"]
    assert [r["chunk_id"] for r in payload["retrieved"]] == ["c1", "c2", "c3"]
    assert record.is_gap == 0


def test_retrieved_saved_when_answer_is_gap(session_factory):
    """答不上时也要留下检索结果：之后的纠正要关联到这些片段"""
    _engine(_hits(), "我不知道").ask("kb1", "P3 年薪多少？", top_k=3)

    record, payload = _saved(session_factory)
    assert record.is_gap == 1
    assert payload["citations"] == []
    assert len(payload["retrieved"]) == 3


def test_no_context_saves_empty_retrieved(session_factory):
    _engine([], "不会被调用").ask("kb1", "任何问题")

    record, payload = _saved(session_factory)
    assert record.is_gap == 1
    assert payload["retrieved"] == []


def test_status_tag_stripped_and_status_saved(session_factory):
    """状态标记只给系统看：不出现在答案里，但状态落库，partial 算缺口"""
    result = _engine(
        _hits(), "[状态:部分]\n迟到 30 分钟以内记录 [1]。资料中没有扣工资的规定。"
    ).ask("kb1", "迟到 10 分钟扣多少工资？", top_k=3)

    record, payload = _saved(session_factory)
    assert "状态" not in result["answer"]
    assert "状态" not in record.answer
    assert result["answer_status"] == "partial"
    assert result["is_gap"] is True
    assert payload["answer_status"] == "partial"
    assert record.is_gap == 1


def test_full_status_saved(session_factory):
    result = _engine(_hits(), "[状态:完整]\n住宿标准 500 元 [1]").ask("kb1", "住宿标准？", top_k=3)

    record, payload = _saved(session_factory)
    assert result["answer_status"] == "full"
    assert payload["answer_status"] == "full"
    assert record.is_gap == 0


def test_no_context_status_is_none(session_factory):
    result = _engine([], "不会被调用").ask("kb1", "任何问题")

    _, payload = _saved(session_factory)
    assert result["answer_status"] == "none"
    assert payload["answer_status"] == "none"
