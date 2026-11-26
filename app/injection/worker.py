"""回灌 worker（Day 26）：把 Verified 经验写进经验集合，并回收关联缺口。

## 任务状态机

    pending ──claim──> running ──成功──> done
                          │
                          └─失败─> retry_count+1
                                     ├─ < 3 次 → 回到 pending（下轮再试）
                                     └─ ≥ 3 次 → failed（不再自动重试，要人工看）

`failed` 不是「已放弃」而是「需要人看」：Chroma 挂了、嵌入维度不对这类问题
重试 100 次也没用，必须让它在审核台/日志里停住。

## 幂等键为什么是 `experience_id:迁移序号`

同一条经验可能被多次回灌（内容更新后再通过、灾难恢复后重建索引），
每次是一个「迁移轮次」。用 `(experience_id, seq)` 做唯一键，重放同一个序号
不会产生第二条任务；要重灌就走 seq+1。不要用 `updated_at`/时间戳做 key ——
重放时时间戳一定不同，等于没有幂等。

## 为什么既不是 `INSERT OR IGNORE`、也不是 `begin_nested()`

- `INSERT OR IGNORE` 是 SQLite 方言（写死在 SQL 里，换库就要改），且**静默吞掉所有**
  约束冲突（外键、NOT NULL 一起吞），出问题查不出来。
- `with db.begin_nested()` 想靠 SAVEPOINT 做局部回滚，但 **pysqlite 的 legacy 事务控制下
  `RELEASE SAVEPOINT` 会提交整个事务**（实测：savepoint 退出后另一个 session 已能看到该行，
  而 `session.in_transaction()` 仍返回 True）。用它的话「approve 的 transition + 建任务」
  原子性等于没有：任务落库了，状态迁移回滚了，worker 会去注入一条没通过的经验。

实际做法：**先查（重放直接返回）→ add + flush → 撞唯一索引则 rollback 并抛
`InjectionRaceError`**，与 `candidate_graph.save_candidate` 的处理保持一致。
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.db.enums import (
    ExperienceRelation,
    ExperienceStatus,
    GapStatus,
    InjectionStatus,
    Trigger,
)
from app.db.models import Experience, InjectionTask, KnowledgeGap
from app.experiences.compare import experience_text
from app.experiences.lifecycle import IllegalTransition, transition

logger = logging.getLogger(__name__)

# 3 次是「瞬时故障」与「真坏了」的分界：网络抖动/进程重启通常在 1-2 次内恢复；
# 第 3 次仍失败基本是配置或数据问题（集合不存在、维度不匹配），继续重试只是浪费。
MAX_RETRIES = 3

# 缺口重问的上限：每问一次 = 1 次检索 + 1 次 LLM（约 3–5 秒）。
# 同簇缺口可能几十条，全问会把 worker 拖成「一条经验跑两分钟」。
MAX_GAP_RECHECKS = 3


class InjectionRaceError(RuntimeError):
    """并发下同一个 injection_key 已被别的事务创建。

    抛出时**本事务已经回滚**（包括调用方 approve 的那次 transition），
    调用方必须据此返回 409，而不是继续用 session 里的对象拼响应 ——
    回滚后对象已过期，读 `exp.status` 会重新查库拿到旧值（candidate），
    那条响应会对外说谎。
    """


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def next_migration_seq(db, experience_id: str) -> int:
    """这条经验的下一个回灌轮次（已排过几条任务 + 1）。

    不用 `status_changes` 的行数：那是状态审计（candidate→verified→deprecated），
    和「回灌了几轮」不是一回事 —— 文档更新后重新回灌并不会新增状态变更。
    """
    count = (
        db.query(func.count(InjectionTask.id))
        .filter(InjectionTask.experience_id == experience_id)
        .scalar()
    )
    return int(count or 0) + 1

def create_injection_task(db, experience_id: str, migration_seq: int) -> InjectionTask:
    """排队一条回灌任务（幂等）。**不提交事务**：调用方（approve）要和状态迁移一起提交。

    幂等分两种情形，处理方式不同：
    - **重放**（key 已存在，通常是换个请求重试）：直接返回已有那条，事务不受影响；
    - **并发**（flush 时撞唯一索引，说明另一事务刚插入同 key）：事务回滚并抛
      `InjectionRaceError`，由调用方返回 409。此时**不能**「返回已有行」——
      本事务的 transition 已被回滚，继续用 session 里的对象会读到旧状态。
    """
    key = f"{experience_id}:{migration_seq}"
    existing = (
        db.query(InjectionTask)
        .filter(InjectionTask.injection_key == key)
        .first()
    )
    if existing is not None:
        logger.info("回灌任务已存在，复用：%s（status=%s）", key, existing.status)
        return existing

    task = InjectionTask(
        id=str(uuid.uuid4()),
        experience_id=experience_id,
        injection_key=key,
        status=InjectionStatus.PENDING.value,
        retry_count=0,
    )
    db.add(task)
    try:
        db.flush()          # 让唯一约束此刻生效，而不是等到 commit 才发现
    except IntegrityError:
        db.rollback()       # 本事务已不可用，连 transition 一起回滚
        raise InjectionRaceError(f"回灌任务已被并发创建：{key}") from None
    return task

def claim_next_task(db, exclude: Optional[Sequence[str]] = None) -> Optional[InjectionTask]:
    """认领最早的一条 pending 任务并标成 running，没有就返回 None。

    用「UPDATE ... WHERE status='pending'」的比较并更新而不是先查后改：
    两个 worker 同时轮询时，先查后改会让两者都认领同一条，经验被注入两次
    （upsert 下危害不大，但缺口重问就会跑两遍、白烧 LLM）。

    `exclude`：本轮已经试过的任务 id。失败的 task 会被放回 pending，
    没有它的话同一个循环会立刻重新认领同一条 —— 「稍后重试」退化成
    「毫秒内连撞 3 次」，瞬时抖动也会把任务直接推成 failed。
    """
    query = db.query(InjectionTask).filter(
        InjectionTask.status == InjectionStatus.PENDING.value
    )
    if exclude:
        query = query.filter(InjectionTask.id.notin_(list(exclude)))
    task = query.order_by(
        InjectionTask.created_at.asc(), InjectionTask.id.asc()
    ).first()
    if task is None:
        return None

    claimed = (
        db.query(InjectionTask)
        .filter(
            InjectionTask.id == task.id,
            InjectionTask.status == InjectionStatus.PENDING.value,
        )
        .update(
            {"status": InjectionStatus.RUNNING.value, "updated_at": _now()},
            synchronize_session=False,
        )
    )
    if not claimed:                      # 被别的 worker 抢先了
        db.rollback()
        return None
    db.commit()
    db.refresh(task)
    return task

def mark_done(db, task: InjectionTask) -> None:
    """注入成功。`running` → `done`（终态：不再被轮询）。"""
    task.status = InjectionStatus.DONE.value
    task.updated_at = _now()
    db.commit()

def mark_failure(db, task: InjectionTask, exc: Optional[BaseException] = None) -> str:
    """注入失败：`retry_count + 1`，未到上限回到 `pending`，到上限转 `failed`。

    返回落定后的状态，方便调用方记日志。**不吞异常信息**：日志里要有
    任务 key、第几次、异常类型 —— 只有 `retry_count` 一个数字是查不出原因的。
    """
    task.retry_count = (task.retry_count or 0) + 1
    if task.retry_count >= MAX_RETRIES:
        task.status = InjectionStatus.FAILED.value
        logger.error(
            "回灌失败（第 %s 次，已达上限）：%s exc=%s",
            task.retry_count, task.injection_key, type(exc).__name__ if exc else "-",
            exc_info=exc,
        )
    else:
        task.status = InjectionStatus.PENDING.value
        logger.warning(
            "回灌失败（第 %s/%s 次，稍后重试）：%s exc=%s",
            task.retry_count, MAX_RETRIES, task.injection_key,
            type(exc).__name__ if exc else "-",
        )
    task.updated_at = _now()
    db.commit()
    return task.status

# ---------- 单条任务的执行 ----------

def _experience_payload(exp: Experience) -> Dict[str, Any]:
    """经验 → 经验集合的一条记录。

    - 文本走 `experience_text`：与 Day 15 比对、Day 22 冲突检测同一口径，
      否则「入库的文本」和「判断用的文本」是两个东西，Day 29 会算出怪相似度；
    - metadata 不能有 None（Chroma 只接受 str/int/float/bool），全部兜底成空串。
    - metadata 字段名是**跨天契约**：`search()` 读 `needs_review` 做降权、
      `parse_citations` 读 `verified_by/verified_at` 做引用展示、Day 29 读过时标记。
      改名要三处一起改。
    """
    return {
        "id": exp.id,
        "content": experience_text(exp.title, exp.scope, exp.content),
        "metadata": {
            "type": "experience",
            "experience_id": exp.id,
            "kb_id": exp.kb_id or "",
            "title": exp.title or "",
            "scope": exp.scope or "",
            "source": exp.source or "",
            "status": exp.status or "",
            # 引用要显示「经验 #id / 审核人 / 时间」（§4.1）
            "verified_by": exp.verified_by or "",
            "verified_at": exp.verified_at or "",
            # Day 27 降权 + Day 29 过时判断都读它；用 bool，Chroma 不接受 None
            "needs_review": bool(exp.needs_review),
        },
    }

def _deprecate_target(db, exp: Experience, vector_store) -> None:
    """把被取代的旧经验置 deprecated 并从经验集合删除（update / conflict 用）。

    旧经验可能已经不是 verified（被别人先废弃了、或本来就是 candidate）——
    `transition` 会抛 IllegalTransition，那种情况只记日志、不当失败：
    重试 3 次也不会成功，转 failed 只会制造一条逃不掉的告警。
    """
    target_id = exp.target_experience_id
    if not target_id:
        return
    try:
        transition(
            db,
            target_id,
            ExperienceStatus.DEPRECATED,
            Trigger.SYSTEM,
            operator="injection_worker",
            commit=False,          # 和任务标 done 同一个事务提交
        )
    except IllegalTransition as exc:
        logger.warning("旧经验无法废弃（跳过）：%s — %s", target_id, exc)
        return
    vector_store.delete_experiences(exp.kb_id, [target_id])

def _do_inject(db, task: InjectionTask, vector_store, ask=None) -> str:
    """执行一条回灌任务，返回结果标签（done 分支统计用）。

    可重入：`upsert` 以经验 id 为向量 id、`delete` 删不存在的 id 不报错，
    所以「执行到一半进程被杀、下轮重来」是安全的。

    顺序固定为「先写新的，再废弃旧的」：废弃是终态（verified→deprecated 不可逆），
    反过来做会在注入失败时留下「旧的没了、新的没进来」的知识空窗。
    """
    exp = db.query(Experience).filter(Experience.id == task.experience_id).first()
    if exp is None:
        raise RuntimeError(f"经验不存在，无法回灌：{task.experience_id}")

    if exp.status != ExperienceStatus.VERIFIED.value:
        # approve 之后又被废弃/驳回：不回灌，也不是失败
        logger.warning("经验状态已不是 verified，跳过回灌：%s（%s）",
                       exp.id, exp.status)
        return "skipped"

    relation = exp.relation or ExperienceRelation.NEW.value
    vector_store.upsert_experiences(exp.kb_id, [_experience_payload(exp)])
    logger.info("已写入经验集合：%s（relation=%s）", exp.id, relation)

    if relation in (ExperienceRelation.UPDATE.value, ExperienceRelation.CONFLICT.value):
        # conflict 也走这条：approve 本身就是「保留新的、废弃旧的」那次裁决（§4.5）
        _deprecate_target(db, exp, vector_store)

    db.commit()

    # 缺口回收放在注入之后：重问要走检索，经验必须已经在集合里。
    # 它自己吞异常（向量已写入，重问超时不该把回灌记成失败）。
    _resolve_related_gaps(db, exp, ask=ask)
    return relation


# ---------- 缺口回收 ----------


def _default_ask(kb_id: str, question: str) -> Dict[str, Any]:
    """重问缺口的默认实现：只问不记 + 读经验集合。

    - persist=False：不写 qa_records / knowledge_gaps。否则内部检查变成「用户提问」，
      Day 31 的问答统计与 confidence 分布全被污染；
    - include_experiences=True：**必须**。今天 ask() 默认不看经验集合（Day 27 才改默认），
      不传这个开关，刚回灌的经验在检索里不存在，缺口永远解不掉；
    - record_gap=False：就算仍答不上，也不该再生成一个缺口。
    """
    from app.rag.qa import get_engine

    return get_engine().ask(
        kb_id, question, persist=False, include_experiences=True, record_gap=False
    )


def _related_gaps(db, exp: Experience) -> List[KnowledgeGap]:
    """这条经验可能解决的 open 缺口：自己的 gap_id + 同簇的其它缺口（含上限）。

    manual 补充没有 gap_id → 没有关联缺口，直接返回空（不猜）。
    """
    if not exp.gap_id:
        return []
    seed = db.query(KnowledgeGap).filter(KnowledgeGap.id == exp.gap_id).first()
    if seed is None or seed.status != GapStatus.OPEN.value:
        return []

    query = db.query(KnowledgeGap).filter(
        KnowledgeGap.kb_id == exp.kb_id,
        KnowledgeGap.status == GapStatus.OPEN.value,
    )
    if seed.cluster_id:
        # 同簇 = 同一个问题的不同问法，一条经验通常一起解决
        query = query.filter(KnowledgeGap.cluster_id == seed.cluster_id)
    else:
        query = query.filter(KnowledgeGap.id == seed.id)

    gaps = query.order_by(KnowledgeGap.created_at.asc()).all()
    if len(gaps) > MAX_GAP_RECHECKS:
        logger.info(
            "关联缺口 %s 条，超过上限 %s，只重问前 %s 条（经验 %s）",
            len(gaps), MAX_GAP_RECHECKS, MAX_GAP_RECHECKS, exp.id,
        )
        gaps = gaps[:MAX_GAP_RECHECKS]
    return gaps


def _resolve_related_gaps(db, exp: Experience, ask=None) -> List[str]:
    """回灌后重问关联缺口，答上了就标 resolved（`resolved_by=experience_injected`）。

    返回被解决的缺口 id。**不抛异常**：向量已经写进去了，LLM 超时不该把回灌打成失败
    （否则 mark_failure 会把一条成功的注入记成失败，白烧重试）。
    """
    ask = ask or _default_ask
    resolved: List[str] = []
    for gap in _related_gaps(db, exp):
        try:
            result = ask(gap.kb_id, gap.question)
        except Exception:  # noqa: BLE001 —— 重问失败不影响回灌本身
            logger.exception("缺口重问失败（跳过）：%s", gap.id)
            continue
        if result.get("answer_status") != "full":
            continue
        gap.status = GapStatus.RESOLVED.value
        gap.resolved_by = "experience_injected"
        db.commit()
        resolved.append(gap.id)
        logger.info("缺口已解决（经验回灌）：%s ← %s", gap.id, exp.id)
    return resolved

# ---------- 轮询 ----------

def process_pending_tasks(
    session_factory=None, vector_store=None, ask=None, limit: Optional[int] = None
) -> Dict[str, int]:
    """把当前所有 pending 任务跑一遍，返回统计（done / skipped / retry / failed）。

    一次一条、每条一个 session：Chroma 调用可能很久（嵌入 + 网络存储），
    拿着 session 等会拖住 SQLite 的写锁（Day 14 的 D-1 同类问题）。

    `limit` 只用于测试/手工跑，防止一次把积压全跑完；生产轮询不传。
    """
    from app.db.session import SessionLocal  # 延迟导入：测试里能替换，也避免循环依赖

    factory = session_factory or SessionLocal
    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()

    stats = {"done": 0, "skipped": 0, "retry": 0, "failed": 0}
    attempted: set[str] = set()      # 本轮已经试过的任务，失败后不要立刻重试
    processed = 0
    while limit is None or processed < limit:
        db = factory()
        try:
            task = claim_next_task(db, exclude=attempted)
            if task is None:
                break
            attempted.add(task.id)
            processed += 1
            try:
                outcome = _do_inject(db, task, vector_store, ask=ask)
            except Exception as exc:          # noqa: BLE001 —— 任何失败都走重试，不冒泡
                db.rollback()                 # 先清掉可能的半截事务，再记失败
                status = mark_failure(db, task, exc)
                stats["failed" if status == InjectionStatus.FAILED.value else "retry"] += 1
                continue
            mark_done(db, task)
            stats["skipped" if outcome == "skipped" else "done"] += 1
        finally:
            db.close()
    return stats
