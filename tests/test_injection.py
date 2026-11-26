"""Day 26：回灌任务的状态机与幂等（Step 3 部分，不碰 Chroma / LLM）。

为什么先测这一层：Chroma 写入失败时，如果状态机本身不可靠，你会分不清
「任务没排上」「没认领到」「写失败」还是「写成功但没标 done」。
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    Base,
    Experience,
    InjectionTask,
    KnowledgeBase,
    KnowledgeGap,
    StatusChange,
)
from app.injection.worker import (
    MAX_GAP_RECHECKS,
    MAX_RETRIES,
    claim_next_task,
    create_injection_task,
    mark_done,
    mark_failure,
    next_migration_seq,
    process_pending_tasks,
)


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'injection.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    db.add(KnowledgeBase(id="kb1", name="测试库"))
    db.add(Experience(id="e1", kb_id="kb1", title="t", content="c", status="verified"))
    db.commit()
    db.close()
    return factory

@pytest.fixture()
def db(factory):
    session = factory()
    yield session
    session.close()

def rows(factory):
    session = factory()
    try:
        return session.query(InjectionTask).order_by(InjectionTask.injection_key).all()
    finally:
        session.close()

# ---------- 排队与幂等 ----------

def test_create_task_is_idempotent(db, factory):
    """同一 (经验, 序号) 排两次 → 只有一行，第二次返回同一行。"""
    first = create_injection_task(db, "e1", 1)
    second = create_injection_task(db, "e1", 1)
    db.commit()

    assert first.id == second.id
    assert len(rows(factory)) == 1
    assert rows(factory)[0].injection_key == "e1:1"

def test_create_task_does_not_commit_by_itself(db, factory):
    """不提交：approve 要和状态迁移一起提交（半成品任务不能被别的 worker 看到）。"""
    create_injection_task(db, "e1", 1)
    assert rows(factory) == []
    db.commit()
    assert len(rows(factory)) == 1

def test_next_migration_seq_increments(db, factory):
    """重灌走 seq+1：同一条经验可以有多轮回灌，但每轮只有一条任务。"""
    assert next_migration_seq(db, "e1") == 1
    create_injection_task(db, "e1", 1)
    db.commit()
    assert next_migration_seq(db, "e1") == 2

    create_injection_task(db, "e1", 2)
    db.commit()
    assert [r.injection_key for r in rows(factory)] == ["e1:1", "e1:2"]

# ---------- 认领 ----------

def test_claim_marks_running_and_is_exclusive(db, factory):
    """认领是独占的：第二次认领拿不到同一条。"""
    create_injection_task(db, "e1", 1)
    db.commit()

    task = claim_next_task(db)
    assert task is not None
    assert task.status == "running"
    assert claim_next_task(db) is None          # 没有别的 pending 了
    assert rows(factory)[0].status == "running"

def test_claim_returns_none_when_nothing_pending(db):
    assert claim_next_task(db) is None

# ---------- 失败与重试 ----------

def test_failure_retries_then_marks_failed(db, factory):
    """第 1、2 次失败回 pending，第 3 次转 failed（不再自动重试）。"""
    create_injection_task(db, "e1", 1)
    db.commit()

    for attempt in range(1, MAX_RETRIES + 1):
        task = claim_next_task(db) if attempt == 1 else (
            db.query(InjectionTask).one()   # 重试轮由 worker 重新认领，这里直接取
        )
        status = mark_failure(db, task, RuntimeError("chroma 挂了"))
        if attempt < MAX_RETRIES:
            assert status == "pending"
            assert rows(factory)[0].retry_count == attempt
        else:
            assert status == "failed"
            assert rows(factory)[0].retry_count == MAX_RETRIES

    # 到 failed 之后不再被认领
    assert claim_next_task(db) is None

def test_mark_done_is_terminal(db, factory):
    create_injection_task(db, "e1", 1)
    db.commit()
    task = claim_next_task(db)
    mark_done(db, task)

    assert rows(factory)[0].status == "done"
    assert claim_next_task(db) is None           # done 不再被轮询

class FakeVectorStore:
    """记录调用顺序，用来验证「先写新的、再废弃旧的」。"""

    def __init__(self, fail_upsert=0):
        self.calls = []
        self.fail_upsert = fail_upsert
        self.vectors = {}

    def upsert_experiences(self, kb_id, items):
        if self.fail_upsert > 0:
            self.fail_upsert -= 1
            raise RuntimeError("chroma 写入失败")
        self.calls.append(("upsert", items[0]["id"]))
        for item in items:
            self.vectors[item["id"]] = item
        return [i["id"] for i in items]

    def delete_experiences(self, kb_id, ids):
        self.calls.append(("delete", tuple(ids)))
        for i in ids:
            self.vectors.pop(i, None)
        return len(ids)

def test_new_relation_writes_experience_only(factory, db):
    """relation=new：只写新的，不动别人。"""
    store = FakeVectorStore()
    create_injection_task(db, "e1", 1)
    db.commit()

    assert process_pending_tasks(session_factory=factory, vector_store=store) == {
        "done": 1, "skipped": 0, "retry": 0, "failed": 0
    }
    assert list(store.vectors) == ["e1"]
    assert store.vectors["e1"]["metadata"]["type"] == "experience"
    # Day 27 的跨天契约：引用要显示审核人/时间，检索要读 needs_review 降权
    assert store.vectors["e1"]["metadata"]["needs_review"] is False
    assert "verified_by" in store.vectors["e1"]["metadata"]
    assert "verified_at" in store.vectors["e1"]["metadata"]
    assert rows(factory)[0].status == "done"

def test_update_deprecates_old_after_writing_new(factory, db):
    """relation=update：先 upsert 新的，再废弃旧的并删旧向量（顺序不能反）。"""
    db.add(Experience(id="new1", kb_id="kb1", title="新", content="600 元/晚",
                      status="verified", relation="update", target_experience_id="e1"))
    db.commit()
    store = FakeVectorStore()
    create_injection_task(db, "new1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store)

    assert store.calls == [("upsert", "new1"), ("delete", ("e1",))]
    assert rows(factory)[0].status == "done"

    after = factory()
    try:
        old = after.query(Experience).filter(Experience.id == "e1").one()
        assert old.status == "deprecated"
        assert old.deprecated_at
        change = after.query(StatusChange).filter(
            StatusChange.experience_id == "e1").one()
        assert change.trigger == "system"
        assert change.operator == "injection_worker"
    finally:
        after.close()

def test_conflict_is_treated_as_update(factory, db):
    """approve 就是「保留新的、废弃旧的」那次裁决（§4.5），所以 conflict 不 skip。"""
    db.add(Experience(id="new1", kb_id="kb1", title="新", content="600 元/晚",
                      status="verified", relation="conflict", target_experience_id="e1"))
    db.commit()
    store = FakeVectorStore()
    create_injection_task(db, "new1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store)

    assert [c[0] for c in store.calls] == ["upsert", "delete"]
    assert list(store.vectors) == ["new1"]

def test_rejected_or_deprecated_experience_is_skipped(factory, db):
    """任务排队后被废弃/驳回：不回灌，也不是失败。"""
    db.query(Experience).filter(Experience.id == "e1").update({"status": "deprecated"})
    db.commit()
    store = FakeVectorStore()
    create_injection_task(db, "e1", 1)
    db.commit()

    stats = process_pending_tasks(session_factory=factory, vector_store=store)

    assert stats["skipped"] == 1
    assert store.calls == []
    assert rows(factory)[0].status == "done"      # 跳过也是「处理完了」

def test_upsert_failure_keeps_task_pending(factory, db):
    """Chroma 挂了：retry_count+1、回到 pending，下一轮还能再跑。"""
    store = FakeVectorStore(fail_upsert=100)
    create_injection_task(db, "e1", 1)
    db.commit()

    stats = process_pending_tasks(session_factory=factory, vector_store=store)

    assert stats["retry"] == 1
    task = rows(factory)[0]
    assert task.status == "pending"
    assert task.retry_count == 1

def test_three_failures_end_as_failed(factory, db):
    """连续 3 次失败：任务转 failed，之后不再被认领。"""
    store = FakeVectorStore(fail_upsert=100)
    create_injection_task(db, "e1", 1)
    db.commit()

    for _ in range(MAX_RETRIES):
        process_pending_tasks(session_factory=factory, vector_store=store)

    assert rows(factory)[0].status == "failed"
    assert rows(factory)[0].retry_count == MAX_RETRIES
    assert process_pending_tasks(session_factory=factory, vector_store=store)["failed"] == 0


# ---------- 缺口回收（Day 26 Step 5）----------


class FakeAsk:
    """记录被问了什么、返回什么状态。"""

    def __init__(self, status="full", error=None):
        self.status = status
        self.error = error
        self.asked = []

    def __call__(self, kb_id, question):
        self.asked.append(question)
        if self.error:
            raise self.error
        return {"answer_status": self.status, "is_gap": self.status != "full"}


def add_gap(factory, gap_id, question, cluster_id="cl1", status="open"):
    session = factory()
    try:
        session.add(KnowledgeGap(
            id=gap_id, kb_id="kb1", question=question, reason="none",
            cluster_id=cluster_id, status=status,
        ))
        session.commit()
    finally:
        session.close()


def link_gap(factory, gap_id, experience_id="e1"):
    session = factory()
    try:
        session.query(Experience).filter(Experience.id == experience_id).update(
            {"gap_id": gap_id}
        )
        session.commit()
    finally:
        session.close()


def gap_row(factory, gap_id="g1"):
    session = factory()
    try:
        return session.query(KnowledgeGap).filter(KnowledgeGap.id == gap_id).one()
    finally:
        session.close()


def test_gap_is_resolved_after_injection(factory, db):
    """回灌后重问答上了 → resolved + resolved_by=experience_injected。"""
    add_gap(factory, "g1", "一线城市住宿标准多少？")
    link_gap(factory, "g1")
    store, ask = FakeVectorStore(), FakeAsk(status="full")
    create_injection_task(db, "e1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    gap = gap_row(factory)
    assert gap.status == "resolved"
    assert gap.resolved_by == "experience_injected"
    assert ask.asked == ["一线城市住宿标准多少？"]


def test_gap_stays_open_when_still_unanswerable(factory, db):
    """还是答不上 → 不动它（不能因为回灌过一次就当成解决了）。"""
    add_gap(factory, "g1", "公司年会在哪里举办？")
    link_gap(factory, "g1")
    store, ask = FakeVectorStore(), FakeAsk(status="none")
    create_injection_task(db, "e1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    gap = gap_row(factory)
    assert gap.status == "open"
    assert gap.resolved_by is None


def test_gap_rechecks_are_capped(factory, db):
    """同簇 5 个 open 缺口，只重问 3 个（上限，防止一条经验跑两分钟）。"""
    for i in range(5):
        add_gap(factory, f"g{i}", f"问题{i}？")
    link_gap(factory, "g0")
    store, ask = FakeVectorStore(), FakeAsk(status="full")
    create_injection_task(db, "e1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    assert len(ask.asked) == MAX_GAP_RECHECKS


def test_only_same_cluster_gaps_are_rechecked(factory, db):
    """别的簇的缺口不该被这条经验顺手解决。"""
    add_gap(factory, "g1", "同簇问题？", cluster_id="cl1")
    add_gap(factory, "g2", "别的簇问题？", cluster_id="cl2")
    link_gap(factory, "g1")
    store, ask = FakeVectorStore(), FakeAsk(status="full")
    create_injection_task(db, "e1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    assert ask.asked == ["同簇问题？"]
    assert gap_row(factory, "g2").status == "open"


def test_gap_recheck_failure_does_not_fail_injection(factory, db):
    """重问抛异常：任务仍然 done（向量已写入），缺口保持 open。"""
    add_gap(factory, "g1", "一线城市住宿标准多少？")
    link_gap(factory, "g1")
    store = FakeVectorStore()
    ask = FakeAsk(error=RuntimeError("LLM 超时"))
    create_injection_task(db, "e1", 1)
    db.commit()

    stats = process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    assert stats["done"] == 1
    assert rows(factory)[0].status == "done"
    assert gap_row(factory).status == "open"


def test_manual_experience_without_gap_asks_nothing(factory, db):
    """manual 补充没有 gap_id：不猜关联缺口，一次也不问。"""
    session = factory()
    try:
        session.query(Experience).filter(Experience.id == "e1").update(
            {"source": "manual"}
        )
        session.commit()
    finally:
        session.close()
    store, ask = FakeVectorStore(), FakeAsk(status="full")
    create_injection_task(db, "e1", 1)
    db.commit()

    process_pending_tasks(session_factory=factory, vector_store=store, ask=ask)

    assert ask.asked == []


def test_default_ask_uses_persist_false_and_experiences(factory, monkeypatch):
    """最容易错的一行：默认实现必须 persist=False + include_experiences=True。"""
    from app.injection.worker import _default_ask
    from app.rag import qa as qa_module

    seen = {}

    class FakeEngine:
        def ask(self, kb_id, question, **kwargs):
            seen.update(kwargs, kb_id=kb_id, question=question)
            return {"answer_status": "full"}

    monkeypatch.setattr(qa_module, "get_engine", lambda: FakeEngine())
    _default_ask("kb1", "一线城市住宿标准多少？")

    assert seen["persist"] is False
    assert seen["include_experiences"] is True
    assert seen["record_gap"] is False
