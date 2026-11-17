"""Day 14 纠正接口测试：幂等 / 失败不留半条 / gap_id 规则 / related_chunks 取 retrieved。

用假 LLM（monkeypatch extract_candidate），不联网。
"""

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import correct as correct_module
from app.db.models import Base, Experience, KnowledgeGap, QARecord
from app.experiences.extract import CorrectionCandidate
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'correct.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(correct_module, "SessionLocal", factory)
    return factory


def _add_qa(factory, kb_id, retrieved=None):
    db = factory()
    try:
        rid = str(uuid.uuid4())
        record = QARecord(
            id=rid, kb_id=kb_id, question="Q", answer="A",
            retrieved_chunks=json.dumps({
                "citations": [{"chunk_id": "cited-1"}],
                "retrieved": retrieved or [
                    {"rank": 1, "chunk_id": "c1"},
                    {"rank": 2, "chunk_id": "c2"},
                ],
                "answer_status": "full",
            }),
        )
        db.add(record)
        db.commit()
        return rid
    finally:
        db.close()


def _mock_extract(monkeypatch, candidate=None, error=None):
    def fake_extract(question, answer, correction, llm):
        if error:
            raise error
        return candidate or CorrectionCandidate(
            title="住宿标准", content="一线城市 600 元", scope="全员",
            evidence=["一线城市 600 元"],
        )

    monkeypatch.setattr(correct_module, "extract_candidate", fake_extract)
    monkeypatch.setattr(correct_module, "get_llm", lambda: "fake-llm")


def test_empty_correction_returns_400(db):
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "   "})
    assert resp.status_code == 400


def test_unknown_record_returns_404(db):
    resp = client.post("/api/ask/nope/correct", json={"correct_answer": "x"})
    assert resp.status_code == 404


def test_correction_creates_candidate_with_full_related_chunks(db, monkeypatch):
    """related_chunks 取全部 retrieved（3 个），不是 citations（只 1 个 cited-1）"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1", retrieved=[
        {"rank": 1, "chunk_id": "c1"},
        {"rank": 2, "chunk_id": "c2"},
        {"rank": 3, "chunk_id": "c3"},
    ])
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "一线城市 600 元"})
    assert resp.status_code == 200
    assert resp.json()["created"] is True
    assert resp.json()["gap_id"] is None

    db2 = db()
    try:
        exp = db2.query(Experience).one()
    finally:
        db2.close()
    assert exp.source == "correction"
    assert exp.relation is None  # Day 14 不填 relation
    assert json.loads(exp.related_chunks) == ["c1", "c2", "c3"]
    assert exp.qa_record_id == rid


def test_gap_id_points_to_triggering_gap(db, monkeypatch):
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    db2 = db()
    try:
        gap = KnowledgeGap(id=str(uuid.uuid4()), kb_id="kb1", qa_record_id=rid,
                           question="Q", reason="none", cluster_id="c1",
                           status="open", count=1)
        db2.add(gap)
        db2.commit()
        gap_id = gap.id  # 关闭 session 前取出，避免 DetachedInstanceError
    finally:
        db2.close()

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "x"})
    assert resp.status_code == 200
    assert resp.json()["gap_id"] == gap_id


def test_correcting_full_answer_without_gap_is_allowed(db, monkeypatch):
    """full 回答被用户纠正时没有缺口，gap_id=None，不拒绝请求"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "x"})
    assert resp.status_code == 200
    assert resp.json()["gap_id"] is None


def test_idempotent_second_correction_returns_same(db, monkeypatch):
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    r1 = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "第一次"})
    r2 = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "第二次"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["created"] is True
    assert r2.json()["created"] is False
    assert r1.json()["experience_id"] == r2.json()["experience_id"]

    db2 = db()
    try:
        assert db2.query(Experience).count() == 1  # 幂等，只有一条
    finally:
        db2.close()


def test_extract_failure_returns_500_and_writes_nothing(db, monkeypatch):
    _mock_extract(monkeypatch, error=RuntimeError("LLM 超时"))
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "x"})
    assert resp.status_code == 500

    db2 = db()
    try:
        assert db2.query(Experience).count() == 0  # 失败不留半条
    finally:
        db2.close()
