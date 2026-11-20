"""Day 19：从提问到审核的端到端集成测试（API 层，LLM 用假对象）。

链路：POST /api/ask → POST /api/ask/{record_id}/correct → GET /api/experiences
      → POST /api/experiences/{id}/approve → GET /api/experiences/{id}/trace

纪律：期望值只能来自「手写常量」或「直接查数据库」，
绝不拿 trace 自己的输出当期望——那样测试永远绿。
"""

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import correct as correct_module
from app.api import experiences as experiences_module
from app.api import qa as qa_api
from app.db.models import (
    Base,
    Experience,
    KnowledgeBase,
    KnowledgeGap,
    QARecord,
    StatusChange,
)
from app.experiences.extract import CorrectionCandidate
from app.graphs import candidate_graph
from app.main import app

client = TestClient(app)
KB_ID = "kb-e2e"
QUESTION = "一线城市住宿标准是多少？"
CORRECTION = "一线城市员工级是 600 元/晚"


class FakeEngine:
    """假 RAG 引擎：写一条真实的 qa_records（带 retrieved），再返回接口要的字段。"""

    def __init__(self, session_factory):
        self.session_factory = session_factory

    def ask(self, kb_id, question, top_k=5, record_gap=True):
        record_id = str(uuid.uuid4())
        session = self.session_factory()
        try:
            session.add(QARecord(
                id=record_id, kb_id=kb_id, question=question, answer="我不知道",
                retrieved_chunks=json.dumps({
                    "citations": [],
                    "retrieved": [{"rank": 1, "chunk_id": "c1"},
                                  {"rank": 2, "chunk_id": "c2"}],
                    "answer_status": "none",
                    "rule_version": "status-v4:e2e",
                }),
                confidence=30, is_gap=1,
            ))
            session.commit()
        finally:
            session.close()
        return {"answer": "我不知道", "citations": [], "confidence": 30,
                "is_gap": True, "answer_status": "none", "record_id": record_id}


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    for module in (correct_module, experiences_module, qa_api):
        monkeypatch.setattr(module, "SessionLocal", factory, raising=False)

    session = factory()
    try:
        session.add(KnowledgeBase(id=KB_ID, name="E2E 测试库"))
        session.commit()
    finally:
        session.close()

    fake_engine = FakeEngine(factory)
    monkeypatch.setattr(qa_api, "get_engine", lambda: fake_engine)

    # 提取器换成固定结果（不联网）。图里引用它的名字是 extract_with_llm
    monkeypatch.setattr(
        candidate_graph, "extract_with_llm",
        lambda question, answer, correction, llm: CorrectionCandidate(
            extractable=True,
            title="一线城市住宿标准",
            content="600 元/晚",
            scope="一线城市员工级",
            evidence=["一线城市住宿是 600 元"],
        ),
    )
    return factory


def ask(question=QUESTION):
    resp = client.post("/api/ask", json={"kb_id": KB_ID, "question": question})
    assert resp.status_code == 200, resp.text
    return resp.json()


def correct(record_id, answer=CORRECTION):
    resp = client.post(f"/api/ask/{record_id}/correct", json={"correct_answer": answer})
    assert resp.status_code == 200, resp.text
    return resp.json()


def approve(experience_id, operator="alice"):
    return client.post(f"/api/experiences/{experience_id}/approve",
                       json={"operator": operator})


def trace(experience_id):
    return client.get(f"/api/experiences/{experience_id}/trace")


def db_rows(factory):
    """直接从数据库取状态变更 —— 期望值的来源之一（不是 trace 自己的输出）。"""
    session = factory()
    try:
        return (
            session.query(StatusChange)
            .order_by(StatusChange.created_at, StatusChange.id)
            .all()
        )
    finally:
        session.close()


def create_manual(db, title="一线城市住宿标准", content="600 元/晚"):
    resp = client.post("/api/experiences", json={
        "kb_id": KB_ID, "title": title, "content": content,
        "scope": "一线城市员工级", "submitted_by": "drafter",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["experience_id"]


# ---------------------------------------------------------------- 链路


def test_full_chain_from_question_to_verified(db):
    """提问 → 纠错 → 列表可见 → 审核通过。"""
    asked = ask()
    record_id = asked["record_id"]
    assert isinstance(record_id, str) and record_id

    created = correct(record_id)
    assert created["created"] is True
    assert created["status"] == "candidate"
    experience_id = created["experience_id"]

    listing = client.get("/api/experiences", params={"kb_id": KB_ID}).json()
    assert [i["experience_id"] for i in listing["items"]] == [experience_id]
    assert listing["items"][0]["question"] == QUESTION
    assert listing["items"][0]["user_input"] == CORRECTION

    approved = approve(experience_id)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "verified"


# ---------------------------------------------------------------- trace


def test_trace_timeline_matches_database(db):
    """本日核心判据：trace 返回的时间线与 status_changes 表逐字段一致。"""
    experience_id = correct(ask()["record_id"])["experience_id"]
    assert approve(experience_id, operator="alice").status_code == 200

    resp = trace(experience_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["packet"]["status"] == "verified"
    assert body["packet"]["verified_by"] == "alice"

    # 期望值来自数据库，不是 trace 自己的输出
    rows = db_rows(db)
    assert len(body["timeline"]) == len(rows) == 1

    # 逐字段对比（只比条数的话，trigger 写错、顺序倒过来都抓不到）
    for item, row in zip(body["timeline"], rows):
        assert item["from_status"] == row.from_status == "candidate"
        assert item["to_status"] == row.to_status == "verified"
        assert item["trigger"] == row.trigger == "manual_review"
        assert item["operator"] == row.operator == "alice"
        assert item["created_at"] == row.created_at


def test_trace_includes_gap_and_evidence(db):
    """来龙去脉：关联缺口、原问答、检索引擎留下的 chunk、比对结果都要能看到。"""
    record_id = ask()["record_id"]
    experience_id = correct(record_id)["experience_id"]

    body = trace(experience_id).json()

    assert body["packet"]["question"] == QUESTION
    assert body["packet"]["answer"] == "我不知道"
    assert body["packet"]["user_input"] == CORRECTION
    # 纠正时取的是「全部 top-k」，不是 citations（citations 为空）
    assert [c["chunk_id"] for c in body["packet"]["related_chunks"]] == ["c1", "c2"]
    # 库里没有 verified 经验 → 比对结论是 new
    assert body["packet"]["relation"] == "new"
    assert body["packet"]["compare"]["compare_failed"] is False


def test_new_candidate_has_empty_timeline(db):
    """创建不是迁移：时间线必须是空列表，不能伪造一行「创建」。"""
    experience_id = create_manual(db)

    resp = trace(experience_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["timeline"] == []
    assert body["packet"]["created_at"]          # 创建时间放在 packet 里，不进时间线
    assert body["packet"]["question"] is None    # manual 没有对应问答
    assert body["gap"] is None                   # 也没有关联缺口


def test_trace_unknown_experience_returns_404(db):
    assert trace("no-such-id").status_code == 404


def test_timeline_is_sorted_by_created_at_then_id(db):
    """时间线不能依赖数据库返回顺序：插入顺序故意打乱，接口必须按时间升序给。"""
    experience_id = create_manual(db)

    session = db()
    try:
        session.add(StatusChange(
            id="chg-late", experience_id=experience_id, from_status="candidate",
            to_status="verified", trigger="manual_review", operator="late",
            created_at="2026-11-19T12:00:00",
        ))
        session.add(StatusChange(
            id="chg-early", experience_id=experience_id, from_status=None,
            to_status="candidate", trigger="system", operator="backfill",
            created_at="2026-11-19T10:00:00",
        ))
        session.commit()
    finally:
        session.close()

    timeline = trace(experience_id).json()["timeline"]
    assert [item["created_at"] for item in timeline] == [
        "2026-11-19T10:00:00", "2026-11-19T12:00:00"
    ]
    assert [item["operator"] for item in timeline] == ["backfill", "late"]


def test_trace_includes_related_gap(db):
    """来龙去脉里的「关联缺口」：以前只能查库，现在 trace 一并给出。"""
    record_id = ask()["record_id"]

    session = db()
    try:
        session.add(KnowledgeGap(
            id="gap-1", kb_id=KB_ID, qa_record_id=record_id,
            question=QUESTION, reason="none", cluster_id="cluster-1",
            status="open", count=1,
        ))
        session.commit()
    finally:
        session.close()

    experience_id = correct(record_id)["experience_id"]
    body = trace(experience_id).json()

    assert body["packet"]["gap_id"] == "gap-1"
    assert body["gap"]["gap_id"] == "gap-1"
    assert body["gap"]["reason"] == "none"
    assert body["gap"]["status"] == "open"
    assert body["gap"]["cluster_id"] == "cluster-1"
    assert body["gap"]["question"] == QUESTION
    assert body["gap"]["missing"] is False


def test_trace_marks_missing_gap(db):
    """缺口被删了也不能 500。"""
    experience_id = create_manual(db)

    session = db()
    try:
        row = session.query(Experience).filter(Experience.id == experience_id).one()
        row.gap_id = "deleted-gap"
        session.commit()
    finally:
        session.close()

    body = trace(experience_id).json()
    assert body["gap"]["missing"] is True


def test_second_approve_is_409_and_does_not_grow_timeline(db):
    experience_id = correct(ask()["record_id"])["experience_id"]
    assert approve(experience_id).status_code == 200

    second = approve(experience_id, operator="bob")
    assert second.status_code == 409

    body = trace(experience_id).json()
    assert len(body["timeline"]) == 1
    assert body["timeline"][0]["operator"] == "alice"


# ---------------------------------------------------------------- 驳回路径


def test_reject_path_is_traced(db):
    experience_id = create_manual(db)
    resp = client.post(f"/api/experiences/{experience_id}/reject",
                       json={"operator": "bob", "reason": "证据不足"})
    assert resp.status_code == 200

    body = trace(experience_id).json()
    assert body["packet"]["status"] == "rejected"
    assert body["packet"]["reject_reason"] == "证据不足"

    rows = db_rows(db)
    assert len(body["timeline"]) == len(rows) == 1
    assert body["timeline"][0]["trigger"] == rows[0].trigger == "reject"
    assert body["timeline"][0]["to_status"] == rows[0].to_status == "rejected"
