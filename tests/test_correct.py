"""Day 14 纠正接口测试：幂等 / 失败不留半条 / gap_id 规则 / related_chunks 取 retrieved。

补充（按评审意见）：
- 用户纠正原文必须留档（evidence.user_input）
- 纠正里没有可提取事实 → 422，且不写库
- 幂等命中要返回「存储的」extract_version，不是当前版本
- 被驳回（rejected）的候选不占用幂等位，允许重新纠正
- 并发撞部分唯一索引时回滚并返回已有的那条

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
from app.graphs import candidate_graph
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'correct.db'}")
    Base.metadata.create_all(engine)  # 含部分唯一索引 uq_exp_qa_record_active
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


def _add_candidate(factory, kb_id, record_id, status="candidate",
                   extract_version="extract-v1:oldoldol", content="旧的候选内容"):
    db = factory()
    try:
        exp = Experience(
            id=str(uuid.uuid4()), kb_id=kb_id, qa_record_id=record_id,
            title="旧标题", content=content, source="correction",
            relation=None, status=status,
            evidence=json.dumps(
                {"extract_version": extract_version, "user_input": "旧输入", "quotes": []},
                ensure_ascii=False,
            ),
        )
        db.add(exp)
        db.commit()
        return exp.id
    finally:
        db.close()


def _mock_extract(monkeypatch, candidate=None, error=None):
    def fake_extract(question, answer, correction, llm):
        if error:
            raise error
        if candidate is not None:
            return candidate
        return default_candidate()

    # Day 17：提取逻辑搬进了图 2，缝也随之移动（断言未改）
    monkeypatch.setattr(candidate_graph, "extract_with_llm", fake_extract)


def default_candidate(content="一线城市 600 元"):
    return CorrectionCandidate(
        extractable=True,
        title="住宿标准",
        content=content,
        scope="全员",
        evidence=[content],
    )


# ---------- 基础校验 ----------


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
    body = resp.json()
    assert body["created"] is True
    assert body["gap_id"] is None
    assert body["status"] == "candidate"
    assert body["extract_version"].startswith("extract-v1:")

    db2 = db()
    try:
        exp = db2.query(Experience).one()
    finally:
        db2.close()
    assert exp.source == "correction"
    assert exp.relation == "new"  # Day 17 起由比对填写；库里还没有 verified 经验 → new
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


# ---------- 用户原文留档 ----------


def test_user_input_is_stored_verbatim(db, monkeypatch):
    """evidence 必须原样保存用户纠正（strip 后），供 Day 18 审核台 / Day 23 证据核对用。"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct",
                       json={"correct_answer": "  一线城市 600 元  "})
    assert resp.status_code == 200

    db2 = db()
    try:
        exp = db2.query(Experience).one()
    finally:
        db2.close()
    evidence = json.loads(exp.evidence)
    assert evidence["user_input"] == "一线城市 600 元"   # 去首尾空白，内容不改
    assert evidence["quotes"] == ["一线城市 600 元"]
    assert evidence["extract_version"].startswith("extract-v1:")


# ---------- 不可提取 → 422 ----------


def test_nothing_extractable_returns_422_and_writes_nothing(db, monkeypatch):
    _mock_extract(monkeypatch, candidate=CorrectionCandidate(
        extractable=False, title="", content="", scope="全员", evidence=[]))
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "不对，你再想想"})
    assert resp.status_code == 422
    assert "没有可提取的明确事实" in resp.json()["detail"]

    db2 = db()
    try:
        assert db2.query(Experience).count() == 0
    finally:
        db2.close()


def test_placeholder_content_counts_as_nothing_extractable(db, monkeypatch):
    """模型不听话：extractable=True 但正文只有占位词 → 仍然 422"""
    _mock_extract(monkeypatch, candidate=CorrectionCandidate(
        extractable=True, title="t", content="未提及", scope="全员", evidence=[]))
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "嗯"})
    assert resp.status_code == 422

    db2 = db()
    try:
        assert db2.query(Experience).count() == 0
    finally:
        db2.close()


def test_extraction_returning_none_returns_500(db, monkeypatch):
    _mock_extract(monkeypatch, candidate=None)
    monkeypatch.setattr(candidate_graph, "extract_with_llm", lambda *a, **k: None)
    rid = _add_qa(db, "kb1")
    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "x"})
    assert resp.status_code == 500


# ---------- 幂等 ----------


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


def test_idempotent_returns_stored_version_not_current(db, monkeypatch):
    """改了 prompt 之后，命中旧候选要报旧版本号，否则版本追溯失效。"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    _add_candidate(db, "kb1", rid, status="candidate",
                   extract_version="extract-v1:oldoldol")

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "新说法"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["created"] is False
    assert body["extract_version"] == "extract-v1:oldoldol"
    assert body["status"] == "candidate"


def test_rejected_candidate_allows_recorrection(db, monkeypatch):
    """被驳回的候选不该占住幂等位，否则用户永远改不了。"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    _add_candidate(db, "kb1", rid, status="rejected")

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "重新纠正"})
    assert resp.status_code == 200
    assert resp.json()["created"] is True

    db2 = db()
    try:
        assert db2.query(Experience).count() == 2
    finally:
        db2.close()


def test_deprecated_candidate_allows_recorrection(db, monkeypatch):
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    _add_candidate(db, "kb1", rid, status="deprecated")

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "重新纠正"})
    assert resp.json()["created"] is True


def test_verified_candidate_blocks_duplicate(db, monkeypatch):
    """已经审核通过的候选仍在「进行中」，重复纠正应返回它而不是再写一条。"""
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    _add_candidate(db, "kb1", rid, status="verified", extract_version="extract-v1:ver")

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "再纠正"})
    assert resp.status_code == 200
    assert resp.json()["created"] is False
    assert resp.json()["status"] == "verified"


def test_unique_index_conflict_returns_existing_row(db, monkeypatch):
    """并发场景：两个请求都通过了 _find_active，第二条撞唯一索引后回滚并返回已有的。

    用 monkeypatch 让第一次查询「查不到」，模拟并发窗口。
    """
    _mock_extract(monkeypatch)
    rid = _add_qa(db, "kb1")
    existing_id = _add_candidate(db, "kb1", rid, status="candidate")

    real_find = correct_module._find_active
    calls = {"n": 0}

    def flaky(db_arg, record_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None          # 模拟：并发请求先查时对方还没提交
        return real_find(db_arg, record_id)

    monkeypatch.setattr(correct_module, "_find_active", flaky)

    resp = client.post(f"/api/ask/{rid}/correct", json={"correct_answer": "并发纠正"})
    assert resp.status_code == 200
    assert resp.json()["created"] is False
    assert resp.json()["experience_id"] == existing_id

    db2 = db()
    try:
        assert db2.query(Experience).count() == 1
    finally:
        db2.close()


# ---------- 唯一索引本身 ----------


def test_index_blocks_two_active_but_allows_manual_rows(db):
    session = db()
    try:
        session.add(_exp_row("e1", "r1", "candidate"))
        session.commit()

        session.add(_exp_row("e2", "r1", "candidate"))
        with pytest.raises(Exception) as exc:
            session.commit()
        assert "IntegrityError" in type(exc.value).__name__
        session.rollback()

        # manual 来源 qa_record_id 为空：多条并存不冲突
        session.add(_exp_row("e3", None, "candidate", source="manual"))
        session.add(_exp_row("e4", None, "candidate", source="manual"))
        session.commit()
        assert session.query(Experience).count() == 3
    finally:
        session.close()


def _exp_row(exp_id, record_id, status, source="correction"):
    return Experience(
        id=exp_id, kb_id="kb1", qa_record_id=record_id, title="t", content="c",
        source=source, relation=None, status=status, evidence="{}",
    )
