"""Day 16 生命周期状态机的验收用例。

第一张表（16 种组合）由人手工写定，不由实现推导——
把实现里的 ALLOWED_TRANSITIONS 反过来当期望，测试就永远不会失败。
"""

import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Experience, StatusChange
from app.experiences import lifecycle
from app.experiences.lifecycle import (
    ALLOWED_TRANSITIONS,
    ConcurrentModification,
    ExperienceNotFound,
    IllegalTransition,
    transition,
)

# 手工写定的期望表：(from, to) → 是否合法
# 只有三条合法，其余 13 种（含自己到自己）全部非法。
EXPECTED_LEGAL = {
    ("candidate", "candidate"): False,
    ("candidate", "verified"): True,
    ("candidate", "deprecated"): False,   # 候选还没确认过，谈不上过时
    ("candidate", "rejected"): True,
    ("verified", "candidate"): False,     # 不能回退
    ("verified", "verified"): False,
    ("verified", "deprecated"): True,
    ("verified", "rejected"): False,      # 已确认的不能「驳回」，只能过时
    ("deprecated", "candidate"): False,   # 终态
    ("deprecated", "verified"): False,
    ("deprecated", "deprecated"): False,
    ("deprecated", "rejected"): False,
    ("rejected", "candidate"): False,     # 终态
    ("rejected", "verified"): False,
    ("rejected", "deprecated"): False,
    ("rejected", "rejected"): False,
}

@pytest.fixture()
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'lc.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    yield session
    session.close()

def make_experience(db, status="candidate", **over):
    """插一条经验，返回 id。注意：**不写 status_changes**（创建不算迁移）。"""
    exp_id = str(uuid.uuid4())
    row = Experience(
        id=exp_id, kb_id="kb1", title="t", content="c",
        source="correction", status=status, evidence="{}",
        needs_review=0,
    )
    for key, value in over.items():
        setattr(row, key, value)
    db.add(row)
    db.commit()
    return exp_id

def logs(db):
    return db.query(StatusChange).all()

def test_table_covers_all_16_combinations():
    """期望表必须覆盖 4×4，一个都不能漏（漏了就等于少测一种组合）"""
    statuses = ["candidate", "verified", "deprecated", "rejected"]
    assert set(EXPECTED_LEGAL) == {(a, b) for a in statuses for b in statuses}

def test_table_agrees_with_implementation():
    """人工写的表要和 ALLOWED_TRANSITIONS 一致。

    这条不是「用实现验证实现」——表是人先写死的，这条只是防止
    以后有人改了实现却忘了这张表（或反之）。
    """
    legal_in_code = {
        (src.value, dst.value)
        for src, dests in ALLOWED_TRANSITIONS.items()
        for dst in dests
    }
    legal_in_table = {k for k, ok in EXPECTED_LEGAL.items() if ok}
    assert legal_in_code == legal_in_table

@pytest.mark.parametrize(("src", "dst", "legal"), [
    (src, dst, ok) for (src, dst), ok in sorted(EXPECTED_LEGAL.items())
])
def test_transition_follows_the_table(db, src, dst, legal):
    exp_id = make_experience(db, status=src)
    before = len(logs(db))

    if legal:
        result = transition(
            db, exp_id, dst, trigger="manual_review" if dst == "verified" else "reject",
            operator="tester", reason="测试原因" if dst == "rejected" else None,
        )
        assert result.status == dst
        assert len(logs(db)) == before + 1          # 恰好多一行
        change = logs(db)[-1]
        assert (change.from_status, change.to_status) == (src, dst)
        assert change.operator == "tester"
    else:
        with pytest.raises(IllegalTransition):
            transition(
                db, exp_id, dst,
                trigger="manual_review", operator="tester",
                reason="测试原因",
            )
        assert db.query(Experience).filter(Experience.id == exp_id).one().status == src
        assert len(logs(db)) == before              # 非法迁移不写日志


# ==========================================================================
# 以下为第 4 步：难测的部分（原子性 / 并发 / 事务边界 / 索引释放 / 参数校验）
# 这些用例靠人工构造难以自然触发，所以用 monkeypatch 和 SQLAlchemy 事件模拟。
# ==========================================================================


@pytest.fixture()
def db_engine(tmp_path):
    """要同时拿到 session 和 engine 的用例（并发测试需要在 engine 上挂事件）。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'lc_engine.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session, engine
    session.close()
    engine.dispose()


# ---------- 原子性：状态和日志要么都改，要么都不改 ----------


def test_status_change_insert_failure_rolls_back_status(db, monkeypatch):
    """写日志失败时，状态变更必须一起回滚。

    否则会出现「状态已变但没日志」的审计黑洞。
    """
    exp_id = make_experience(db, status="candidate")

    class BoomStatusChange:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("写日志失败")

    monkeypatch.setattr(lifecycle, "StatusChange", BoomStatusChange)

    with pytest.raises(RuntimeError):
        transition(db, exp_id, "verified", "manual_review", "tester")

    row = db.query(Experience).filter(Experience.id == exp_id).one()
    assert row.status == "candidate"      # 回滚了
    assert row.verified_by is None
    assert row.verified_at is None
    assert logs(db) == []


# ---------- 并发：读到之后被抢改，必须报错而不是覆盖 ----------


def test_concurrent_modification_is_detected(db_engine):
    """模拟「读到 candidate 之后、UPDATE 之前，别人把它改成了 rejected」。

    在 engine 的 before_cursor_execute 上挂一个事件，看到 UPDATE experiences
    就先在同一条连接上把状态改成 rejected（等价于另一个事务抢先提交），
    然后我们自己的 `WHERE status='candidate'` 影响 0 行 → 必须报 ConcurrentModification。

    注意：这里把竞争对手的写入也做在同一个事务里（同一个连接），是为了避开
    SQLite 写锁；真正要验证的是「影响 0 行就要报错」这个守卫，而不是锁行为。
    """
    db, engine = db_engine
    exp_id = make_experience(db, status="candidate")
    state = {"competed": False}

    def compete(conn, cursor, statement, parameters, context, executemany):
        if state["competed"]:
            return
        if statement.lstrip().upper().startswith("UPDATE EXPERIENCES"):
            state["competed"] = True       # 先置位，避免递归触发本监听器
            cursor.execute(
                "UPDATE experiences SET status='rejected' WHERE id=?", (exp_id,)
            )

    event.listen(engine, "before_cursor_execute", compete)
    try:
        with pytest.raises(ConcurrentModification):
            transition(db, exp_id, "verified", "manual_review", "tester")
    finally:
        event.remove(engine, "before_cursor_execute", compete)

    assert state["competed"], "监听器没被触发，这条用例其实没测到并发路径"
    # 整个事务回滚（含竞争对手的写入），所以回到 candidate，且没有日志
    row = db.query(Experience).filter(Experience.id == exp_id).one()
    assert row.status == "candidate"
    assert logs(db) == []


def test_concurrent_modification_is_illegal_transition_subclass():
    """Day 18 会统一映射成 409，但两个异常在日志里要能分开。"""
    assert issubclass(ConcurrentModification, IllegalTransition)


# ---------- 事务边界：commit=False 由调用方提交 ----------


def test_commit_false_is_invisible_until_caller_commits(tmp_path):
    """Day 26 要在同一事务里「approve + 写 injection_tasks」，所以必须支持不提交。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'commit_false.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    first = factory()
    exp_id = make_experience(first, status="candidate")
    try:
        transition(first, exp_id, "verified", "manual_review", "tester", commit=False)

        other = factory()
        try:
            assert other.query(Experience).filter(
                Experience.id == exp_id).one().status == "candidate"
            assert other.query(StatusChange).count() == 0
        finally:
            other.close()

        first.rollback()                    # 调用方回滚 → 什么都没发生

        third = factory()
        try:
            assert third.query(Experience).filter(
                Experience.id == exp_id).one().status == "candidate"
            assert third.query(StatusChange).count() == 0
        finally:
            third.close()
    finally:
        first.close()
        engine.dispose()


def test_commit_true_is_immediately_visible(tmp_path):
    """对照组：commit=True 时另一个会话立刻能看到（证明上面那条不是环境问题）。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'commit_true.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    first = factory()
    exp_id = make_experience(first, status="candidate")
    transition(first, exp_id, "verified", "manual_review", "tester")

    other = factory()
    try:
        assert other.query(Experience).filter(
            Experience.id == exp_id).one().status == "verified"
        assert other.query(StatusChange).count() == 1
    finally:
        other.close()
        first.close()
        engine.dispose()


# ---------- needs_review 不是状态，迁移不得改动 ----------


@pytest.mark.parametrize(("src", "dst", "trigger", "reason"), [
    ("candidate", "verified", "manual_review", None),
    ("candidate", "rejected", "reject", "原因"),
    ("verified", "deprecated", "document_update", None),
])
def test_needs_review_is_not_touched(db, src, dst, trigger, reason):
    """设计文档 §4.6：needs_review 是独立标记，不属于状态机。"""
    exp_id = make_experience(db, status=src, needs_review=1)

    result = transition(db, exp_id, dst, trigger, "tester", reason=reason)

    assert result.needs_review == 1
    row = db.query(Experience).filter(Experience.id == exp_id).one()
    assert row.needs_review == 1


# ---------- 附带字段 ----------


def test_verified_fills_verified_by_and_at(db):
    exp_id = make_experience(db, status="candidate")
    result = transition(db, exp_id, "verified", "manual_review", "alice")
    assert result.verified_by == "alice"
    assert result.verified_at                       # ISO 字符串非空
    assert result.reject_reason is None
    assert result.deprecated_at is None


def test_rejected_fills_reject_reason(db):
    exp_id = make_experience(db, status="candidate")
    result = transition(db, exp_id, "rejected", "reject", "admin", reason="  证据不足  ")
    assert result.reject_reason == "证据不足"        # 去首尾空白
    assert result.verified_by is None


def test_deprecated_fills_deprecated_at(db):
    exp_id = make_experience(db, status="verified")
    result = transition(db, exp_id, "deprecated", "document_update", "system")
    assert result.deprecated_at
    assert result.verified_by is None                # 不重复写


def test_trigger_is_recorded_in_log(db):
    exp_id = make_experience(db, status="candidate")
    transition(db, exp_id, "verified", "manual_review", "alice")
    assert logs(db)[-1].trigger == "manual_review"


# ---------- 参数校验（都是 400 类错误，不是状态机拒绝）----------


def test_reject_without_reason_is_rejected(db):
    exp_id = make_experience(db, status="candidate")
    with pytest.raises(ValueError) as exc:
        transition(db, exp_id, "rejected", "reject", "admin")
    assert "原因" in str(exc.value)
    assert db.query(Experience).filter(Experience.id == exp_id).one().status == "candidate"
    assert logs(db) == []


def test_blank_reason_is_rejected(db):
    exp_id = make_experience(db, status="candidate")
    with pytest.raises(ValueError):
        transition(db, exp_id, "rejected", "reject", "admin", reason="   ")


def test_blank_operator_is_rejected(db):
    exp_id = make_experience(db, status="candidate")
    with pytest.raises(ValueError) as exc:
        transition(db, exp_id, "verified", "manual_review", "   ")
    assert "operator" in str(exc.value)
    assert logs(db) == []


def test_unknown_status_is_rejected(db):
    exp_id = make_experience(db, status="candidate")
    with pytest.raises(ValueError) as exc:
        transition(db, exp_id, "approved", "manual_review", "alice")
    assert "未知的经验状态" in str(exc.value)


def test_unknown_trigger_is_rejected(db):
    exp_id = make_experience(db, status="candidate")
    with pytest.raises(ValueError) as exc:
        transition(db, exp_id, "verified", "clicked_button", "alice")
    assert "未知的触发来源" in str(exc.value)


def test_missing_experience_raises_not_found(db):
    with pytest.raises(ExperienceNotFound):
        transition(db, "no-such-id", "verified", "manual_review", "alice")


def test_enum_values_are_accepted(db):
    """to_status / trigger 传枚举也要能用（Day 17/26 的调用方会直接传枚举）。"""
    from app.db.enums import ExperienceStatus, Trigger

    exp_id = make_experience(db, status="candidate")
    result = transition(db, exp_id, ExperienceStatus.VERIFIED, Trigger.MANUAL_REVIEW, "alice")
    assert result.status == "verified"


# ---------- 与部分唯一索引的关系 ----------


def test_rejected_releases_the_partial_unique_index(db):
    """候选被驳回后会退出 uq_exp_qa_record_active，用户可以重新纠正同一条问答。"""
    first_id = make_experience(db, status="candidate", qa_record_id="r-reject")

    with pytest.raises(IntegrityError):
        make_experience(db, status="candidate", qa_record_id="r-reject")
    db.rollback()

    transition(db, first_id, "rejected", "reject", "admin", reason="答错了")

    # 现在能再建一条同 qa_record_id 的候选
    second_id = make_experience(db, status="candidate", qa_record_id="r-reject")
    assert second_id != first_id


def test_deprecated_releases_the_partial_unique_index(db):
    first_id = make_experience(db, status="verified", qa_record_id="r-deprecate")

    with pytest.raises(IntegrityError):
        make_experience(db, status="candidate", qa_record_id="r-deprecate")
    db.rollback()

    transition(db, first_id, "deprecated", "document_update", "system")

    assert make_experience(db, status="candidate", qa_record_id="r-deprecate")
