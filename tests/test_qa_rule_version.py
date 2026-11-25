"""判定规则版本：不同规则代际的 qa_records 必须能被区分开，统计只取当前规则的数据

用临时数据库，不联网、不碰真实数据。
"""

import json

import pytest
from langchain_core.globals import set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, QARecord
from app.rag import qa as qa_module
from app.rag.qa import (
    REFUSAL_HINTS,
    RULE_LABEL,
    RULE_VERSION,
    SYSTEM_PROMPT,
    RAGEngine,
    compute_rule_version,
    retrieval_mode,
)
from app.rag.records import current_rule_records


class FakeStore:
    def search(self, kb_id, question, top_k=5, **kwargs):
        return [
            {"id": "c1", "content": "住宿标准 500 元", "similarity": 0.8, "header_path": "第四章",
             "metadata": {"document_id": "d1"}, "source": "document"}
        ]


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    set_llm_cache(None)
    engine = create_engine(f"sqlite:///{tmp_path / 'rv.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(qa_module, "SessionLocal", factory)
    return factory


def _ask(kb_id="kb1"):
    engine = RAGEngine.__new__(RAGEngine)
    engine.vector_store = FakeStore()
    engine.llm = FakeListChatModel(responses=["[状态:完整]\n住宿标准 500 元 [1]"])
    engine.ask(kb_id, "住宿标准？")


def _insert_raw(factory, kb_id, payload):
    """直接插一条指定 payload 的记录，模拟历史数据"""
    db = factory()
    try:
        db.add(QARecord(id=f"r-{kb_id}-{len(json.dumps(payload))}", kb_id=kb_id, question="q",
                        answer="a", retrieved_chunks=json.dumps(payload), confidence=0, is_gap=0))
        db.commit()
    finally:
        db.close()


def test_rule_version_format():
    assert RULE_VERSION.startswith(RULE_LABEL + ":")
    assert len(RULE_VERSION.split(":")[1]) == 8


def test_rule_version_is_deterministic():
    assert compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS, retrieval_mode()) == RULE_VERSION


def test_rule_version_changes_with_prompt():
    """改了提示词，版本必须自动变——否则新旧口径的数据会被当成同一批"""
    assert compute_rule_version(SYSTEM_PROMPT + " ", REFUSAL_HINTS,
                                retrieval_mode()) != RULE_VERSION


def test_rule_version_changes_with_hints():
    assert compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS + ("新词",),
                                retrieval_mode()) != RULE_VERSION


def test_rule_version_changes_with_label():
    # 不能写死某个标签：RULE_LABEL 以后还会 +1，写死的标签迟早恰好等于当前值
    assert compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS, retrieval_mode(),
                                label=RULE_LABEL + "-next") \
        != RULE_VERSION


def test_rule_version_changes_with_retrieval():
    """检索配置会改变判定结果（L-N-05 从 none 变 partial），必须进版本哈希"""
    assert compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS, "hybrid") != \
        compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS, "vector")


def test_new_records_carry_rule_version(session_factory):
    _ask()
    db = session_factory()
    try:
        payload = json.loads(db.query(QARecord).one().retrieved_chunks)
    finally:
        db.close()
    assert payload["rule_version"] == RULE_VERSION


def test_current_rule_records_excludes_legacy_and_other_versions(session_factory):
    _ask("kb1")  # 当前规则
    # 旧数据：没有 rule_version
    _insert_raw(session_factory, "kb1", {"citations": [], "retrieved": []})
    # 有状态但没版本（提示词 v1/v2 混在一起，无法区分）
    _insert_raw(session_factory, "kb1", {"answer_status": "full"})
    # 有版本但不是当前版本
    other = {"answer_status": "full", "rule_version": "status-v1:deadbeef"}
    _insert_raw(session_factory, "kb1", other)

    db = session_factory()
    try:
        assert db.query(QARecord).count() == 4
        rows = current_rule_records(db).all()
    finally:
        db.close()

    assert len(rows) == 1
    assert json.loads(rows[0].retrieved_chunks)["rule_version"] == RULE_VERSION


def test_current_rule_records_filters_by_kb(session_factory):
    _ask("kb1")
    _ask("kb2")
    db = session_factory()
    try:
        assert current_rule_records(db).count() == 2
        assert current_rule_records(db, kb_id="kb1").count() == 1
        assert current_rule_records(db, kb_id="nope").count() == 0
    finally:
        db.close()
