"""Day 18：审核包（`GET /api/experiences/{id}`）的用例。

这一层最容易出问题的地方是**关联数据缺失**：chunk 悬空、旧经验被删、evidence 是坏 JSON。
原则是只标 missing / 返回 null，绝不能让整个请求 500 —— 否则审核台会因为一条脏数据打不开。
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import experiences as experiences_module
from app.db.models import Base, Chunk, Document, Experience, KnowledgeBase, QARecord
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'packet.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(experiences_module, "SessionLocal", factory)
    session = factory()
    try:
        session.add(KnowledgeBase(id="kb1", name="测试库"))
        session.commit()
    finally:
        session.close()
    return factory


def add_qa(db, qa_id="r1", question="一线城市住宿标准是多少？", answer="我不知道"):
    session = db()
    try:
        session.add(QARecord(id=qa_id, kb_id="kb1", question=question, answer=answer))
        session.commit()
    finally:
        session.close()


def add_document_with_chunks(db):
    session = db()
    try:
        session.add(Document(id="d1", kb_id="kb1", name="HR-2024-001-差旅管理制度v1.md"))
        session.add(Chunk(
            id="c1", document_id="d1", content="一线城市员工级 500 元/晚",
            content_hash="h1", header_path="第四章 住宿标准", sequence=1,
        ))
        session.commit()
    finally:
        session.close()


def add_experience(db, exp_id="e1", **over):
    session = db()
    try:
        row = Experience(
            id=exp_id, kb_id="kb1", title="一线城市住宿", content="600 元/晚",
            source="correction", status="candidate", scope="一线城市员工级",
            evidence=json.dumps({"extract_version": "extract-v1:abcd1234",
                                 "user_input": "一线城市住宿是 600 元",
                                 "quotes": ["一线城市住宿是 600 元"],
                                 "submitted_by": "alice"}),
            related_chunks=json.dumps(["c1"]),
        )
        for key, value in over.items():
            setattr(row, key, value)
        session.add(row)
        session.commit()
    finally:
        session.close()


def get(exp_id="e1"):
    return client.get(f"/api/experiences/{exp_id}")


# ---------- 基础 ----------


def test_unknown_experience_returns_404(db):
    assert get("no-such").status_code == 404


def test_packet_includes_question_and_answer_for_correction(db):
    add_qa(db)
    add_experience(db, qa_record_id="r1")

    body = get().json()
    assert body["question"] == "一线城市住宿标准是多少？"
    assert body["answer"] == "我不知道"
    assert body["user_input"] == "一线城市住宿是 600 元"
    assert body["submitted_by"] == "alice"
    assert body["extract_version"] == "extract-v1:abcd1234"


def test_manual_experience_has_null_question(db):
    """manual 没有对应问答：question/answer 是 None，不是空串、更不是报错。"""
    add_experience(db, source="manual", qa_record_id=None)

    body = get().json()
    assert body["question"] is None
    assert body["answer"] is None
    assert body["experience_id"] == "e1"


# ---------- 关联片段 ----------


def test_related_chunk_resolved_to_content_and_doc_name(db):
    add_document_with_chunks(db)
    add_experience(db, related_chunks=json.dumps(["c1"]))

    chunk = get().json()["related_chunks"][0]
    assert chunk["chunk_id"] == "c1"
    assert chunk["missing"] is False
    assert "500 元/晚" in chunk["content"]
    assert chunk["header_path"] == "第四章 住宿标准"
    assert chunk["doc_name"] == "HR-2024-001-差旅管理制度v1.md"


def test_dangling_chunk_is_marked_missing_not_500(db):
    """语料做过 drop_dup_docs / reingest，旧 chunk id 可能悬空 —— 不能因此打不开审核台。"""
    add_document_with_chunks(db)
    add_experience(db, related_chunks=json.dumps(["c1", "gone"]))

    resp = get()
    assert resp.status_code == 200
    chunks = resp.json()["related_chunks"]
    assert [c["chunk_id"] for c in chunks] == ["c1", "gone"]
    assert chunks[1]["missing"] is True
    assert chunks[1]["content"] == ""


# ---------- 脏数据 ----------


def test_broken_evidence_json_does_not_break_packet(db):
    add_experience(db, evidence="{not json")

    resp = get()
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_input"] is None
    assert body["quotes"] == []
    assert body["compare"] is None


def test_broken_related_chunks_json_does_not_break_packet(db):
    add_experience(db, related_chunks="not-json")

    resp = get()
    assert resp.status_code == 200
    assert resp.json()["related_chunks"] == []


def test_evidence_that_is_a_list_is_tolerated(db):
    add_experience(db, evidence=json.dumps(["a", "b"]))
    assert get().status_code == 200


# ---------- 旧经验与比对 ----------


def test_target_experience_is_expanded(db):
    session = db()
    try:
        session.add(Experience(
            id="old", kb_id="kb1", title="一线城市住宿", content="500 元/晚",
            source="correction", status="verified", scope="一线城市员工级",
            evidence="{}",
        ))
        session.commit()
    finally:
        session.close()

    add_experience(db, relation="conflict", target_experience_id="old")

    body = get().json()
    assert body["relation"] == "conflict"
    assert body["target_experience"]["experience_id"] == "old"
    assert body["target_experience"]["content"] == "500 元/晚"
    assert body["target_experience"]["status"] == "verified"
    assert body["target_experience"]["missing"] is False


def test_missing_target_experience_is_marked(db):
    add_experience(db, relation="update", target_experience_id="deleted")

    body = get().json()
    assert body["target_experience"]["missing"] is True


def test_compare_detail_is_parsed(db):
    add_experience(db, evidence=json.dumps({
        "user_input": "600",
        "compare": {
            "compare_version": "compare-v1:deadbeef",
            "similarity": 0.98,
            "reason": "数值冲突",
            "compare_failed": True,
            "matches": [
                {"experience_id": "old", "similarity": 0.98, "relation": "conflict",
                 "same_item": True, "content_relation": "矛盾", "reason": "数值冲突"},
                {"experience_id": "other", "similarity": 0.7, "relation": "new",
                 "same_item": False, "content_relation": "一致或补充", "reason": "不同条款"},
            ],
        },
    }))

    compare = get().json()["compare"]
    assert compare["compare_version"] == "compare-v1:deadbeef"
    assert compare["similarity"] == 0.98
    assert compare["compare_failed"] is True
    assert len(compare["matches"]) == 2
    # 部分失败时已判出的冲突不能丢，UI 要靠这个标红
    assert compare["has_conflict"] is True


def test_compare_absent_returns_null(db):
    add_experience(db)          # 没调过比对的候选（Day 14 时期的数据）
    assert get().json()["compare"] is None


# ---------- 与列表口径一致 ----------


def test_packet_reflects_review_history_fields(db):
    add_experience(
        db, status="rejected", reject_reason="证据不足",
    )
    body = get().json()
    assert body["status"] == "rejected"
    assert body["reject_reason"] == "证据不足"


# ---------- 预审明细（Day 25）----------


def pre_review_evidence(**over):
    base = {
        "user_input": "一线城市住宿是 600 元",
        "pre_review": {
            "status": "block",
            "reason": "1 处与文档明确矛盾（conflict-v1:b44d9fb4）",
            "rule_hits": ["C1"],
            "conflict_status": "conflict",
            "contradicting": [{
                "chunk_id": "c1",
                "quote": "一线城市员工级 500 元/晚",
                "reason": "候选写 600",
            }],
            "degraded_count": 0,
            "versions": {"conflict": "conflict-v1:b44d9fb4",
                         "evidence": "evidence-v1:98cf0cd2",
                         "policy": "policy-v1:87fc0269"},
            "policy": {"min_contradictions": 1},
            "scores": None,
        },
    }
    base["pre_review"].update(over.pop("pre_review", {}))
    base.update(over)
    return json.dumps(base)


def test_pre_review_detail_carries_quote_and_chunk_source(db):
    """M4 的验收点：审核包必须能把矛盾原文和它出自哪份文档交出去。"""
    add_document_with_chunks(db)
    add_experience(db, evidence=pre_review_evidence(), pre_review_status="block",
                   pre_review_reason="1 处与文档明确矛盾")

    detail = get().json()["pre_review_detail"]
    assert detail["status"] == "block"
    assert detail["rule_hits"] == ["C1"]
    assert detail["versions"]["policy"] == "policy-v1:87fc0269"
    assert len(detail["contradicting"]) == 1
    first = detail["contradicting"][0]
    assert first["quote"] == "一线城市员工级 500 元/晚"
    assert first["reason"] == "候选写 600"
    assert first["chunk_id"] == "c1"
    # 出处回填：矛盾片段不一定在 related_chunks 里，也得能查到文档名
    assert first["doc_name"] == "HR-2024-001-差旅管理制度v1.md"
    assert first["header_path"] == "第四章 住宿标准"


def test_pre_review_detail_absent_returns_null(db):
    """Day 17–19 写的占位行没有 pre_review 键 → None，不能 500。"""
    add_experience(db)
    body = get()
    assert body.status_code == 200
    assert body.json()["pre_review_detail"] is None


def test_pre_review_detail_tolerates_broken_shapes(db):
    """手改过 / 旧版本写歪的 evidence 也不能把审核台打不开。"""
    add_experience(db, evidence=json.dumps({"pre_review": "坏数据"}))
    assert get().json()["pre_review_detail"] is None

    add_experience(db, "e2", evidence=json.dumps({
        "pre_review": {"status": None, "contradicting": ["不是字典", {"quote": "q"}],
                      "degraded_count": "3", "rule_hits": "C1"},
    }))
    detail = get("e2").json()["pre_review_detail"]
    assert detail["contradicting"][0]["quote"] == "q"
    assert detail["contradicting"][0]["chunk_id"] == ""
    assert detail["degraded_count"] == 0        # 非法类型归 0，不猜
    assert detail["rule_hits"] == []
