"""Day 26：`ask()` 的两个开关（persist / include_experiences）。

为什么单独测这两个参数：
- persist=False 若失效，回灌后重问缺口会把「内部检查」写成用户问答，污染 Day 31 的
  统计与 confidence 分布；
- include_experiences 若没传下去，经验集合永远不参与检索，缺口永远 resolved 不掉，
  表现和「worker 根本没写进 Chroma」一模一样，很难查。

全部离线：假向量库 + FakeListChatModel + 临时数据库。
"""

import pytest
from langchain_core.globals import set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, KnowledgeGap, QARecord
from app.rag import qa as qa_module
from app.rag.qa import RAGEngine


def hits():
    return [
        {"id": "c1", "content": "一线城市员工级住宿标准为 500 元/晚",
         "similarity": 0.92, "header_path": "第三章 住宿标准",
         "metadata": {"document_id": "d1"}, "source": "document"},
        {"id": "c2", "content": "二线城市员工级住宿标准为 350 元/晚",
         "similarity": 0.71, "header_path": "第三章 住宿标准",
         "metadata": {"document_id": "d1"}, "source": "document"},
    ]

class FakeStore:
    """记录每次 search 的入参，用来断言 include_experiences 真的传下去了。"""

    def __init__(self, results):
        self.results = results
        self.calls = []

    def search(self, kb_id, question, top_k=5, **kwargs):
        self.calls.append(kwargs)
        return self.results[:top_k]

@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    set_llm_cache(None)          # 假模型不走缓存
    engine = create_engine(f"sqlite:///{tmp_path / 'ask_options.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(qa_module, "SessionLocal", factory)
    return factory

def build_engine(results, answer):
    engine = RAGEngine.__new__(RAGEngine)   # 跳过 __init__，不加载真实模型
    engine.vector_store = FakeStore(results)
    engine.llm = FakeListChatModel(responses=[answer])
    return engine

def counts(factory):
    db = factory()
    try:
        return db.query(QARecord).count(), db.query(KnowledgeGap).count()
    finally:
        db.close()

# ---------- persist ----------

def test_ask_persist_false_writes_nothing(session_factory):
    """答得上、persist=False → 一条都不写，record_id 为 None。"""
    engine = build_engine(hits(), "一线城市员工级住宿标准为 500 元/晚[1]。")

    result = engine.ask("kb1", "一线城市住宿标准多少？", persist=False)

    assert result["answer_status"] == "full"
    assert result["record_id"] is None
    assert counts(session_factory) == (0, 0)

def test_ask_persist_false_does_not_write_gap_when_unanswerable(session_factory):
    """答不上、record_gap=True 但 persist=False → 也不能只写一半。"""
    engine = build_engine(hits(), "我不知道，文档中未找到相关内容。")

    result = engine.ask("kb1", "公司年会在哪里举办？", record_gap=True, persist=False)

    assert result["answer_status"] == "none"
    assert result["is_gap"] is True
    assert result["record_id"] is None
    assert counts(session_factory) == (0, 0)

def test_ask_persist_false_with_empty_retrieval_writes_nothing(session_factory):
    """检索为空走 _handle_no_context：这条分支最容易漏改。"""
    engine = build_engine([], "我不会被调用")

    result = engine.ask("kb1", "公司年会在哪里举办？", record_gap=True, persist=False)

    assert result["answer_status"] == "none"
    assert result["record_id"] is None
    assert counts(session_factory) == (0, 0)

def test_ask_default_still_persists(session_factory):
    """默认行为不能被改坏：不传 persist 时照旧写 qa_records（缺口交给图 1，这里不验）。"""
    engine = build_engine(hits(), "我不知道。")

    result = engine.ask("kb1", "公司年会在哪里举办？", record_gap=False)

    assert result["record_id"] is not None
    qa_count, _ = counts(session_factory)
    assert qa_count == 1

# ---------- include_experiences ----------

def test_ask_passes_include_experiences_to_store(session_factory):
    """Step 5 靠它读到回灌的经验：开关必须真的传到 vector_store.search。"""
    engine = build_engine(hits(), "500 元/晚[1]。")

    engine.ask("kb1", "一线城市住宿标准多少？", persist=False, include_experiences=True)
    assert engine.vector_store.calls[-1].get("include_experiences") is True

    # Day 27 起默认值是 None（= 由 settings.retrieval_include_experiences 决定，默认开），
    # 「能不能关」仍然要能关：显式传 False 必须真的关掉。
    engine.ask("kb1", "一线城市住宿标准多少？", persist=False)
    assert engine.vector_store.calls[-1].get("include_experiences") is None

    engine.ask("kb1", "一线城市住宿标准多少？", persist=False, include_experiences=False)
    assert engine.vector_store.calls[-1].get("include_experiences") is False
