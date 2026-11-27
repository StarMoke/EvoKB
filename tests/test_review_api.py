"""Day 18：approve / reject 接口的用例。

重点钉住三件事：
1. **异常捕获顺序**：对已通过的经验再点通过 → 409，不是 400
   （IllegalTransition 继承 ValueError，顺序写反就会错判）
2. 状态变更全部走 transition()，日志行数、operator、trigger 都对得上
3. operator / 驳回原因必填
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import experiences as experiences_module
from app.db.models import Base, Experience, InjectionTask, KnowledgeBase, StatusChange
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'review.db'}")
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


def make_candidate(db, exp_id="e1", status="candidate", **over):
    session = db()
    try:
        row = Experience(
            id=exp_id, kb_id="kb1", title="候选", content="内容",
            source="manual", status=status, scope="全员",
            evidence=json.dumps({"user_input": "内容", "submitted_by": "alice"}),
            related_chunks="[]",
        )
        for key, value in over.items():
            setattr(row, key, value)
        session.add(row)
        session.commit()
    finally:
        session.close()


def logs(db):
    session = db()
    try:
        return session.query(StatusChange).all()
    finally:
        session.close()


def tasks(db):
    session = db()
    try:
        return session.query(InjectionTask).all()
    finally:
        session.close()


def exp_row(db, exp_id="e1"):
    session = db()
    try:
        return session.query(Experience).filter(Experience.id == exp_id).one()
    finally:
        session.close()


def approve(exp_id="e1", operator="alice"):
    return client.post(f"/api/experiences/{exp_id}/approve", json={"operator": operator})


def reject(exp_id="e1", operator="bob", reason="证据不足"):
    return client.post(
        f"/api/experiences/{exp_id}/reject",
        json={"operator": operator, "reason": reason},
    )


# ---------- 成功路径 ----------


def test_approve_moves_to_verified_and_writes_one_log(db):
    make_candidate(db)
    resp = approve()

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "verified"
    assert body["operator"] == "alice"
    assert body["trigger"] == "manual_review"

    row = exp_row(db)
    assert row.status == "verified"
    assert row.verified_by == "alice"
    assert row.verified_at

    changes = logs(db)
    assert len(changes) == 1
    assert (changes[0].from_status, changes[0].to_status) == ("candidate", "verified")
    assert changes[0].trigger == "manual_review"
    assert changes[0].operator == "alice"


def test_reject_moves_to_rejected_with_reason(db):
    make_candidate(db)
    resp = reject()

    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"
    assert resp.json()["reject_reason"] == "证据不足"


# ---------- 回灌任务（Day 26）----------


def test_approve_enqueues_injection_task_in_same_transaction(db):
    """approve 必须在同一事务里排一条回灌任务（`experience:1`）。"""
    make_candidate(db)
    assert approve().status_code == 200

    rows = tasks(db)
    assert len(rows) == 1
    assert rows[0].experience_id == "e1"
    assert rows[0].injection_key == "e1:1"
    assert rows[0].status == "pending"
    assert rows[0].retry_count == 0


def test_reject_does_not_enqueue_injection(db):
    """驳回不进回灌队列（否则 worker 会去注入一条被否决的知识）。"""
    make_candidate(db)
    assert reject().status_code == 200
    assert tasks(db) == []


def test_second_approve_is_409_and_enqueues_nothing_new(db):
    """重复通过：409，且不能多出一条任务（幂等靠 transition 的 CAS 拦住）。"""
    make_candidate(db)
    assert approve().status_code == 200
    assert approve().status_code == 409

    assert len(tasks(db)) == 1
    assert len(logs(db)) == 1


def test_failed_transition_leaves_no_task(db):
    """迁移失败时不能留下孤儿任务：一开始就是 verified 的经验再点通过 → 409，任务数 0。"""
    make_candidate(db, status="verified")

    assert approve().status_code == 409
    assert tasks(db) == []


def test_reject_writes_row_and_log(db):
    """驳回的副作用字段与日志（Day 18 的断言，Day 26 插入时被打散，这里补回）。"""
    make_candidate(db)
    assert reject().status_code == 200

    row = exp_row(db)
    assert row.status == "rejected"
    assert row.reject_reason == "证据不足"

    changes = logs(db)
    assert len(changes) == 1
    assert changes[0].to_status == "rejected"
    assert changes[0].trigger == "reject"
    assert changes[0].operator == "bob"


# ---------- 待复核（Day 29）----------


class FakeExperienceStore:
    def __init__(self):
        self.upserted = []
        self.deleted = []

    def upsert_experiences(self, kb_id, items):
        self.upserted.extend(items)
        return [i["id"] for i in items]

    def delete_experiences(self, kb_id, ids):
        self.deleted.extend(ids)
        return len(ids)


def list_experiences(**params):
    return client.get("/api/experiences", params={"kb_id": "kb1", **params})


def test_list_can_filter_needs_review(db):
    """Day 29：审核台「待复核」标签页靠这个参数取数。"""
    make_candidate(db, "e_review", status="verified", needs_review=1)
    make_candidate(db, "e_ok", status="verified", needs_review=0)

    body = list_experiences(status="verified", needs_review="true").json()

    assert [i["experience_id"] for i in body["items"]] == ["e_review"]
    assert body["items"][0]["needs_review"] is True


def test_confirm_clears_flag_and_syncs_vector(db, monkeypatch):
    """维持 Verified：清 needs_review 并重写向量 metadata（不清 metadata 则降权仍在）。"""
    store = FakeExperienceStore()
    monkeypatch.setattr(
        experiences_module, "get_vector_store", lambda: store, raising=False
    )
    monkeypatch.setattr(
        "app.index.vector_store.get_vector_store", lambda: store
    )
    make_candidate(db, status="verified", needs_review=1)

    resp = client.post("/api/experiences/e1/confirm", json={"operator": "alice"})

    assert resp.status_code == 200
    assert resp.json()["needs_review"] is False
    assert exp_row(db).needs_review == 0
    assert exp_row(db).status == "verified"          # 清标记不改状态
    assert store.upserted[0]["metadata"]["needs_review"] is False


def test_confirm_rejects_non_verified(db):
    make_candidate(db)                                # candidate
    resp = client.post("/api/experiences/e1/confirm", json={"operator": "alice"})
    assert resp.status_code == 409


def test_deprecate_transitions_and_deletes_vector(db, monkeypatch):
    """转 Deprecated：走状态机（留审计）+ 删经验向量（否则检索还能命中）。"""
    store = FakeExperienceStore()
    monkeypatch.setattr(
        "app.index.vector_store.get_vector_store", lambda: store
    )
    make_candidate(db, status="verified", needs_review=1)

    resp = client.post(
        "/api/experiences/e1/deprecate",
        json={"operator": "alice", "reason": "住宿标准已改版"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "deprecated"
    assert resp.json()["trigger"] == "manual_deprecate"

    row = exp_row(db)
    assert row.status == "deprecated"
    assert row.deprecated_at

    changes = logs(db)
    assert changes[0].trigger == "manual_deprecate"
    assert store.deleted == ["e1"]


def test_deprecate_rejects_candidate(db):
    make_candidate(db)                                # candidate → deprecated 非法
    resp = client.post(
        "/api/experiences/e1/deprecate", json={"operator": "alice"}
    )
    assert resp.status_code == 409


def test_approve_allows_conflict_relation(db):
    """relation=conflict 不拦（旧经验的废弃是 Day 26 的事），但审核台会提示。"""
    make_candidate(db, relation="conflict", target_experience_id=None)
    assert approve().status_code == 200
    assert exp_row(db).status == "verified"


def test_approve_keeps_needs_review_untouched(db):
    """needs_review 不是状态，审核动作不该顺手清掉它。"""
    make_candidate(db, needs_review=1)
    approve()
    assert exp_row(db).needs_review == 1


# ---------- 异常映射（顺序是坑）----------


def test_approving_twice_returns_409_not_400(db):
    """核心用例：第二次通过必须是 409（状态冲突），不能被当成参数错误。"""
    make_candidate(db)
    assert approve().status_code == 200

    second = approve(operator="bob")
    assert second.status_code == 409, second.json()
    assert len(logs(db)) == 1          # 第二次没有新增日志


def test_rejecting_verified_returns_409(db):
    """verified → rejected 不在白名单里（只能过时），是状态冲突不是参数错。"""
    make_candidate(db, status="verified")
    resp = reject()
    assert resp.status_code == 409
    assert logs(db) == []


def test_approving_unknown_experience_returns_404(db):
    resp = approve("no-such-id")
    assert resp.status_code == 404


def test_approving_rejected_is_409(db):
    """终态不可转出。"""
    make_candidate(db, status="rejected")
    assert approve().status_code == 409


# ---------- 参数校验 ----------


@pytest.mark.parametrize("operator", ["", "   "])
def test_blank_operator_returns_400(db, operator):
    make_candidate(db)
    resp = approve(operator=operator)
    assert resp.status_code == 400
    assert "审核人" in resp.json()["detail"]
    assert exp_row(db).status == "candidate"
    assert logs(db) == []


@pytest.mark.parametrize("reason", ["", "   "])
def test_blank_reason_returns_400(db, reason):
    make_candidate(db)
    resp = reject(reason=reason)
    assert resp.status_code == 400
    assert "原因" in resp.json()["detail"]
    assert exp_row(db).status == "candidate"
    assert logs(db) == []


def test_reject_blank_operator_returns_400(db):
    make_candidate(db)
    assert reject(operator="  ").status_code == 400
    assert logs(db) == []
