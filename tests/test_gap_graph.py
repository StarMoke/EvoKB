"""Day 11 缺口记录 + LangGraph 图 1 的测试。

覆盖：
- reason 映射（none / partial / full 拒绝），并与 app.rag.qa 的 STATUS_* 钉住防漂移
- normalize_question（问法规范化，全角/半角问号、末尾标点）
- 图 1：新缺口落库、同题两次 = 1 簇 2 行、reason 正确
- ask() 触发：默认记缺口、record_gap=False 不记、_handle_no_context 也记、写库失败不影响返回

用临时库 + 假 LLM / 假向量库，不联网、不碰真实数据。
"""

import pytest
from langchain_core.globals import set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

from app.db.enums import GapReason
from app.db.models import Base, KnowledgeGap, QARecord
from app.gaps.detect import normalize_question, reason_from_answer_status
from app.graphs.gap_graph import run_gap_graph
from app.rag import qa as qa_module
from app.rag.qa import STATUS_FULL, STATUS_NONE, STATUS_PARTIAL, RAGEngine


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    set_llm_cache(None)
    engine = create_engine(f"sqlite:///{tmp_path / 'gap.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(qa_module, "SessionLocal", factory)
    return factory


# ---------- reason 映射 ----------


def test_reason_none_and_partial():
    assert reason_from_answer_status(STATUS_NONE) == GapReason.NONE.value == "none"
    assert reason_from_answer_status(STATUS_PARTIAL) == GapReason.PARTIAL.value == "partial"


def test_reason_full_raises():
    """full 不该进缺口图，传进来算调用方 bug，抛错而不是静默写脏数据"""
    with pytest.raises(ValueError):
        reason_from_answer_status(STATUS_FULL)


def test_reason_matches_qa_status_constants():
    """detect.py 用字符串字面量避免循环 import，这里把两者钉在一起防漂移"""
    assert reason_from_answer_status(qa_module.STATUS_NONE) == "none"
    assert reason_from_answer_status(qa_module.STATUS_PARTIAL) == "partial"


# ---------- normalize_question ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("年假几天？", "年假几天"),
        ("年假几天?", "年假几天"),
        ("  年假几天  ", "年假几天"),
        ("年假几天。", "年假几天"),
        ("年假几天？！", "年假几天"),
    ],
)
def test_normalize_question(raw, expected):
    assert normalize_question(raw) == expected


# ---------- 图 1 ----------


def test_new_gap_is_saved_with_reason(session_factory):
    result = run_gap_graph(
        qa_record_id="r1", kb_id="kb1", question="每月交通补贴是多少？",
        answer_status=STATUS_NONE, session_factory=session_factory,
    )
    db = session_factory()
    try:
        gap = db.query(KnowledgeGap).one()
    finally:
        db.close()
    assert gap.qa_record_id == "r1"
    assert gap.kb_id == "kb1"
    assert gap.question == "每月交通补贴是多少"  # 规范化后去掉了问号
    assert gap.reason == "none"
    assert gap.cluster_id == result["cluster_id"]
    assert gap.count == 1
    assert gap.status == "open"


def test_same_question_twice_forms_one_cluster_two_rows(session_factory):
    r1 = run_gap_graph("r1", "kb1", "年假几天？", STATUS_NONE, session_factory=session_factory)
    r2 = run_gap_graph("r2", "kb1", "年假几天?", STATUS_NONE, session_factory=session_factory)

    db = session_factory()
    try:
        rows = db.query(KnowledgeGap).all()
    finally:
        db.close()

    assert len(rows) == 2                       # 每次出现记一行
    assert {g.cluster_id for g in rows} == {r1["cluster_id"]}  # 同簇共享 cluster_id
    assert r1["cluster_id"] == r2["cluster_id"]

    db = session_factory()
    try:
        agg = db.query(func.count(KnowledgeGap.id)).filter(
            KnowledgeGap.cluster_id == r1["cluster_id"]).scalar()
    finally:
        db.close()
    assert agg == 2                             # count 真值 = GROUP BY cluster_id


def test_partial_reason_is_saved(session_factory):
    run_gap_graph("r1", "kb1", "迟到了怎么办？", STATUS_PARTIAL, session_factory=session_factory)
    db = session_factory()
    try:
        gap = db.query(KnowledgeGap).one()
    finally:
        db.close()
    assert gap.reason == "partial"


# ---------- ask() 触发与隔离 ----------


def _hits():
    return [
        {"id": "c1", "content": "住宿标准 500 元", "similarity": 0.8,
         "header_path": "第四章", "metadata": {"document_id": "d1"}, "source": "document"}
    ]


class FakeStore:
    def search(self, kb_id, question, top_k=5, **kwargs):
        return _hits()


class EmptyStore:
    def search(self, kb_id, question, top_k=5, **kwargs):
        return []


def _engine(answer):
    engine = RAGEngine.__new__(RAGEngine)  # 跳过 __init__，不加载真实模型
    engine.vector_store = FakeStore()
    engine.llm = FakeListChatModel(responses=[answer])
    return engine


def test_ask_records_gap_by_default(session_factory):
    _engine("[状态:部分]\n只能答一部分 [1]").ask("kb1", "迟到了怎么办？")
    db = session_factory()
    try:
        qa = db.query(QARecord).one()
        gap = db.query(KnowledgeGap).one()
    finally:
        db.close()
    assert qa.is_gap == 1
    assert gap.reason == "partial"
    assert gap.qa_record_id == qa.id
    assert gap.kb_id == "kb1"


def test_record_gap_false_skips_gap(session_factory):
    _engine("[状态:部分]\n只能答一部分 [1]").ask("kb1", "迟到了怎么办？", record_gap=False)
    db = session_factory()
    try:
        assert db.query(QARecord).count() == 1
        assert db.query(KnowledgeGap).count() == 0
    finally:
        db.close()


def test_no_context_also_records_gap(session_factory):
    """检索结果为空的那条路径（_handle_no_context）也要进缺口表，reason=none"""
    engine = RAGEngine.__new__(RAGEngine)
    engine.vector_store = EmptyStore()
    engine.llm = FakeListChatModel(responses=["不会被调用"])
    engine.ask("kb1", "任何问题")
    db = session_factory()
    try:
        qa = db.query(QARecord).one()
        gap = db.query(KnowledgeGap).one()
    finally:
        db.close()
    assert qa.is_gap == 1
    assert gap.reason == "none"
    assert gap.qa_record_id == qa.id


def test_gap_write_failure_does_not_break_ask(session_factory, monkeypatch):
    """缺口写入失败只记日志，ask() 照常返回答案"""
    def boom(*args, **kwargs):
        raise RuntimeError("写入失败")

    monkeypatch.setattr(qa_module, "run_gap_graph", boom)
    result = _engine("[状态:部分]\n只能答一部分 [1]").ask("kb1", "迟到了怎么办？")
    db = session_factory()
    try:
        assert db.query(QARecord).count() == 1
        assert db.query(KnowledgeGap).count() == 0
    finally:
        db.close()
    assert result["answer_status"] == "partial"
    assert result["is_gap"] is True
