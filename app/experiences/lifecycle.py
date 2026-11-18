"""经验的生命周期状态机（Day 16）。

为什么单独一个模块、只留一个写入口：
状态字段（experiences.status）一旦有第二处能改，状态机就名存实亡——
任何地方都能把 Candidate 直接改成 Verified，「升级必须人工确认」这条红线就废了。
所以本模块只提供 transition()，且 status_changes 是追加型日志，不提供修改/删除。

合法迁移只有三条（其余 13 种组合全部拒绝，含自己到自己）：
    candidate → verified
    candidate → rejected
    verified  → deprecated

补充约定：
- 创建候选时不写 status_changes（Day 18 验收「5 通过 + 3 驳回 = 8 条记录」才对得上）
- needs_review 不是状态，transition 不得改动它（设计文档 §4.6）
- 被 rejected / deprecated 的候选会退出 uq_exp_qa_record_active 部分唯一索引，
  用户可以重新纠正同一条问答——这是预期行为，不是 bug
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from app.db.enums import ExperienceStatus, Trigger
from app.db.models import Experience, StatusChange


class LifecycleError(Exception):
    """生命周期操作失败（基类，便于外层统一捕获）"""

class ExperienceNotFound(LifecycleError, LookupError):
    """经验条目不存在（Day 18 映射 404）"""

class IllegalTransition(LifecycleError, ValueError):
    """不允许的状态迁移（Day 18 映射 409）"""

class ConcurrentModification(IllegalTransition):
    """状态在读取之后被其他操作改掉了（比较并更新影响 0 行）。

    单独一个类型是为了在日志/告警里把「本来就不允许」和「被别人抢先改了」分开：
    两者对调用方都是 409，但排查时含义完全不同。
    """

# 合法迁移的单一事实来源。没写进来的组合一律拒绝（含 candidate → deprecated）。
ALLOWED_TRANSITIONS = {
    ExperienceStatus.CANDIDATE: {ExperienceStatus.VERIFIED, ExperienceStatus.REJECTED},
    ExperienceStatus.VERIFIED: {ExperienceStatus.DEPRECATED},
}


def _as_status(value) -> ExperienceStatus:
    """枚举或字符串都接受；不在枚举里的值明确报错（不要默默当成非法迁移）。"""
    if isinstance(value, ExperienceStatus):
        return value
    try:
        return ExperienceStatus(value)
    except ValueError:
        raise ValueError(f"未知的经验状态：{value!r}") from None


def _as_trigger(value) -> Trigger:
    if isinstance(value, Trigger):
        return value
    try:
        return Trigger(value)
    except ValueError:
        raise ValueError(f"未知的触发来源：{value!r}") from None


def transition(
    db,
    experience_id: str,
    to_status,
    trigger,
    operator: str,
    reason: Optional[str] = None,
    commit: bool = True,
):
    """执行一次合法状态迁移，并在同一事务里追加一条 status_changes。

    db         调用方的 session。**本次调用不负责关闭它**。
    commit     True：函数内提交（审核台直接调用的情形）。
               False：只 flush，由调用方提交/回滚。Day 26 要在
               「approve + 写 injection_tasks」的同一事务里复用，所以留了这个口子。
    reason     驳回时**必填**（Day 18 要求驳回必须填原因），写到 reject_reason。

    为什么用「比较并更新」而不是先查后改：
    两个管理员同时对同一条候选点「通过」和「驳回」，先查再改会让两者都成功，
    最后状态是后写的那一个，且日志里两条迁移都「合法」——审计就不可信了。
    这里把读到的旧状态作为 UPDATE 的 WHERE 条件，被抢先修改时影响 0 行 → 报错。

    副作用字段（只在本函数里写）：
      → verified   填 verified_by / verified_at
      → rejected   填 reject_reason
      → deprecated 填 deprecated_at
    needs_review 不是状态，本函数**不碰它**（设计文档 §4.6）。
    """
    target = _as_status(to_status)
    trig = _as_trigger(trigger)

    operator = (operator or "").strip()
    if not operator:
        raise ValueError("operator 不能为空")
    reason = (reason or "").strip()
    if target is ExperienceStatus.REJECTED and not reason:
        raise ValueError("驳回必须填写原因（reject_reason）")

    current_exp = db.query(Experience).filter(Experience.id == experience_id).first()
    if current_exp is None:
        raise ExperienceNotFound(f"没有找到经验条目：{experience_id}")

    current = _as_status(current_exp.status)
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise IllegalTransition(
            f"不允许的状态迁移：{current.value} → {target.value}"
        )

    now = datetime.now(timezone.utc).isoformat()
    values = {"status": target.value}
    if target is ExperienceStatus.VERIFIED:
        values["verified_by"] = operator
        values["verified_at"] = now
    elif target is ExperienceStatus.REJECTED:
        values["reject_reason"] = reason
    elif target is ExperienceStatus.DEPRECATED:
        values["deprecated_at"] = now

    try:
        affected = (
            db.query(Experience)
            .filter(
                Experience.id == experience_id,
                Experience.status == current.value,  # ← 比较并更新：状态变了就影响 0 行
            )
            .update(values, synchronize_session=False)
        )
        if affected != 1:
            raise ConcurrentModification(
                f"经验 {experience_id} 的状态已被其他操作修改"
                f"（期望 {current.value}）"
            )

        db.add(
            StatusChange(
                id=str(uuid.uuid4()),
                experience_id=experience_id,
                from_status=current.value,
                to_status=target.value,
                trigger=trig.value,
                operator=operator,
                created_at=now,
            )
        )

        if commit:
            db.commit()
        else:
            db.flush()
    except Exception:
        # 任何一步失败都整体回滚：状态不允许改了一半而日志没写（或反过来）。
        #
        # 注意：这里是 `db.rollback()`，会回滚**调用方的整个事务**。
        # 若调用方在同一事务里已经 add 了别的东西（如 Day 26 的 injection_tasks），
        # 它们也会被一起回滚。多数情况下这正是想要的（要么都成功要么都不做），
        # 但调用方必须知道这一点：不要在 transition 之后再「只回滚状态」。
        db.rollback()
        raise

    db.refresh(current_exp)  # bulk update 不会同步到身份映射，重新读一次
    return current_exp
