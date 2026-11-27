"""经验接口（Day 17 起）：管理员补充候选 + 候选列表。

- `POST /api/experiences`：管理员补充，走**同一张图 2**（`source=manual`）。
  与用户纠正共享比对、预审占位、落库逻辑，区别只在 extract 节点：
  管理员给的是结构化内容，直接透传、不调 LLM。
- `GET /api/experiences`：候选列表（Day 18 审核台的数据源），只返回摘要。

审核动作（approve / reject）与详情（审核包）是 Day 18 的后半部分；trace 是 Day 19。
"""

import json
import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.correct import CorrectResponse, run_graph_or_raise, serialize_candidate
from app.db.enums import ExperienceStatus, Trigger
from app.db.models import (
    Chunk,
    Document,
    Experience,
    KnowledgeBase,
    KnowledgeGap,
    QARecord,
    StatusChange,
)
from app.db.session import SessionLocal
from app.experiences.lifecycle import (
    ExperienceNotFound,
    IllegalTransition,
    transition,
)
from app.injection.worker import (
    InjectionRaceError,
    create_injection_task,
    next_migration_seq,
)

router = APIRouter(prefix="/api", tags=["experiences"])

logger = logging.getLogger(__name__)

# 预审结果的展示优先级。block 排最后不是笔误：
# block 已被自动拦截（默认不显示），展开时也不急；flag 是「可能有问题但没拦」，最需要人先看。
# NULL（Day 25：预审未完成 failed）排**最前**：系统没给出判断，等于全靠人看，
# 它不是「flag 重点提示」也不是「pass 放行」，审核人必须自己从头核。
PRE_REVIEW_RANK = {None: 0, "flag": 1, "pass": 2, "block": 3}
_UNKNOWN_RANK = 9   # 未来新增的枚举值：不认识就排最后，不抢已有优先级


# ---------------------------------------------------------------- 管理员补充


class ManualCandidateRequest(BaseModel):
    kb_id: str
    title: str
    content: str
    scope: str = "全员"          # 没填就是全员（与提取 prompt 的默认保持一致）
    submitted_by: str = "admin"  # 暂无用户体系（非目标），先代填，写进 evidence


@router.post("/experiences", response_model=CorrectResponse)
def create_manual_candidate(req: ManualCandidateRequest):
    """管理员补充候选知识。

    校验顺序：参数（400）→ 知识库存在（404）→ 跑图。
    参数校验放最前，避免为了一个空标题去查库。
    """
    title = (req.title or "").strip()
    content = (req.content or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    if not content:
        raise HTTPException(status_code=400, detail="内容不能为空")

    db = SessionLocal()
    try:
        exists = db.query(KnowledgeBase).filter(KnowledgeBase.id == req.kb_id).first()
        if exists is None:
            raise HTTPException(status_code=404, detail="没有找到这个知识库")
    finally:
        db.close()

    state = run_graph_or_raise({
        "source": "manual",
        "kb_id": req.kb_id,
        "manual_title": title,
        "manual_content": content,
        "manual_scope": (req.scope or "").strip() or "全员",
        "submitted_by": (req.submitted_by or "").strip() or "admin",
    })

    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == state["experience_id"]).one()
        return serialize_candidate(exp, state.get("created", True))
    finally:
        db.close()


# ---------------------------------------------------------------- 候选列表


class CandidateItem(BaseModel):
    experience_id: str
    title: str
    content: str
    scope: str
    source: str
    status: str
    relation: Optional[str] = None
    pre_review_status: Optional[str] = None
    pre_review_reason: Optional[str] = None
    gap_id: Optional[str] = None
    qa_record_id: Optional[str] = None
    question: str = ""          # 原问题；manual 路径没有，返回空串
    user_input: str = ""        # 用户纠正 / 管理员补充原文
    submitted_by: str = ""
    needs_review: bool = False
    confidence: Optional[float] = None
    created_at: Optional[str] = None


class CandidateListResponse(BaseModel):
    items: List[CandidateItem]
    total: int
    limit: int
    offset: int


def _parse_evidence(evidence_json: Optional[str]) -> dict:
    """把 evidence 解析成 dict。坏 JSON / 非 dict 一律返回空 dict，不让接口 500。"""
    try:
        data = json.loads(evidence_json or "{}")
    except (json.JSONDecodeError, AttributeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _evidence_fields(evidence_json: Optional[str]) -> tuple:
    """从 evidence 取 user_input / submitted_by。坏 JSON 不能把列表打成 500。"""
    data = _parse_evidence(evidence_json)
    user_input = data.get("user_input")
    submitted_by = data.get("submitted_by")
    return (
        user_input if isinstance(user_input, str) else "",
        submitted_by if isinstance(submitted_by, str) else "",
    )


def _confidence_sort_value(confidence: Optional[float]) -> tuple:
    """置信度降序，NULL 排最后。

    None 既不能参与取负，也不能和数字比大小，所以做成两段式：
    先按「是不是 NULL」分组（NULL 组排在后面），组内再按降序。
    """
    if confidence is None:
        return (1, 0.0)
    return (0, -confidence)


@router.get("/experiences", response_model=CandidateListResponse)
def list_experiences(
    kb_id: str,
    status: str = "candidate",
    include_blocked: bool = False,
    needs_review: Optional[bool] = None,
    limit: int = 50,
    offset: int = 0,
):
    """候选列表（审核台数据源）。

    排序：pre_review_status 优先级 → confidence 降序（NULL 最后）
          → created_at 升序 → id 升序。
    优先级顺序：预审未完成(NULL) → flag → pass → block（见 PRE_REVIEW_RANK）。
    后两级不是装饰：只按前两级排时，同分记录顺序不定，页面每次刷新都会跳（Day 13 踩过）。

    `include_blocked=False`（默认）：预审判为 block 的候选不返回。
    **NULL 不隐藏**：预审未完成不是「拦下了」，是「没判断」，必须让人看见。
    """
    try:
        status_value = ExperienceStatus(status).value
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"未知的经验状态：{status}"
        ) from None

    if limit <= 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit 应在 1–200 之间")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")

    db = SessionLocal()
    try:
        rows_query = db.query(Experience).filter(
            Experience.kb_id == kb_id, Experience.status == status_value
        )
        if needs_review is not None:
            # needs_review 是 Integer 0/1（SQLite 用整数模拟布尔）
            rows_query = rows_query.filter(
                Experience.needs_review == int(needs_review)
            )
        rows = rows_query.all()

        # 原问题批量取，避免 N+1（一页 50 条会变成 51 次查询）
        qa_ids = [r.qa_record_id for r in rows if r.qa_record_id]
        questions = {}
        if qa_ids:
            for qa_id, question in (
                db.query(QARecord.id, QARecord.question)
                .filter(QARecord.id.in_(qa_ids))
                .all()
            ):
                questions[qa_id] = question
    finally:
        db.close()

    if not include_blocked:
        rows = [r for r in rows if r.pre_review_status != "block"]

    def sort_key(row):
        return (
            PRE_REVIEW_RANK.get(row.pre_review_status, _UNKNOWN_RANK),
            _confidence_sort_value(row.confidence),
            row.created_at or "",
            row.id,
        )

    rows.sort(key=sort_key)
    total = len(rows)                     # 过滤 block + 排序之后才是真实总数
    page = rows[offset: offset + limit]

    items = []
    for row in page:
        user_input, submitted_by = _evidence_fields(row.evidence)
        items.append(CandidateItem(
            experience_id=row.id,
            title=row.title or "",
            content=row.content or "",
            scope=row.scope or "",
            source=row.source or "",
            status=row.status or "",
            relation=row.relation,
            pre_review_status=row.pre_review_status,
            pre_review_reason=row.pre_review_reason,
            gap_id=row.gap_id,
            qa_record_id=row.qa_record_id,
            question=questions.get(row.qa_record_id, ""),
            user_input=user_input,
            submitted_by=submitted_by,
            needs_review=bool(row.needs_review),
            confidence=row.confidence,
            created_at=row.created_at,
        ))

    return CandidateListResponse(items=items, total=total, limit=limit, offset=offset)


# ---------------------------------------------------------------- 审核包（详情）


class ChunkRef(BaseModel):
    chunk_id: str
    doc_name: str = ""
    header_path: str = ""
    content: str = ""
    status: str = ""      # active / pending_review / deprecated（Day 29 审核台标「已变更」）
    missing: bool = False   # 语料做过 drop_dup_docs / reingest，旧 chunk id 可能悬空


class TargetExperienceRef(BaseModel):
    experience_id: str
    title: str = ""
    scope: str = ""
    content: str = ""
    status: str = ""
    missing: bool = False


class CompareMatch(BaseModel):
    experience_id: str = ""
    similarity: Optional[float] = None
    relation: Optional[str] = None
    same_item: Optional[bool] = None
    content_relation: Optional[str] = None
    reason: str = ""


class CompareInfo(BaseModel):
    compare_version: Optional[str] = None
    similarity: Optional[float] = None
    reason: str = ""
    compare_failed: bool = False
    matches: List[CompareMatch] = []
    # 便于 UI 标红：部分失败时已判出的冲突不能丢（否则会当成「可以放心通过」）
    has_conflict: bool = False


class ContradictionRef(BaseModel):
    """预审判出的矛盾点（Day 25）：审核台要能直接读到「哪句话和候选冲突」。"""

    chunk_id: str = ""
    doc_name: str = ""      # build_review_packet 回填，方便对上「关联文档片段」
    header_path: str = ""
    quote: str = ""
    reason: str = ""


class PreReviewDetail(BaseModel):
    """`evidence.pre_review` 的对外形状（Day 25）。

    老候选（Day 17–19 写的占位行）没有这个键 → 整个 detail 为 None，UI 按「未记录」处理。
    """

    status: Optional[str] = None            # pass / flag / block / failed
    reason: str = ""
    rule_hits: List[str] = []
    conflict_status: str = ""
    contradicting: List[ContradictionRef] = []
    degraded_count: int = 0
    versions: dict = {}
    policy: dict = {}
    scores: Optional[dict] = None


class ReviewPacket(BaseModel):
    experience_id: str
    title: str = ""
    content: str = ""
    scope: str = ""
    source: str = ""
    status: str = ""
    relation: Optional[str] = None
    needs_review: bool = False
    confidence: Optional[float] = None
    pre_review_status: Optional[str] = None
    pre_review_reason: Optional[str] = None
    gap_id: Optional[str] = None
    qa_record_id: Optional[str] = None
    question: Optional[str] = None       # manual 路径为 None（没有对应问答）
    answer: Optional[str] = None
    user_input: Optional[str] = None     # 用户纠正 / 管理员补充原文
    submitted_by: Optional[str] = None
    extract_version: Optional[str] = None
    quotes: List[str] = []
    related_chunks: List[ChunkRef] = []
    target_experience: Optional[TargetExperienceRef] = None
    compare: Optional[CompareInfo] = None
    pre_review_detail: Optional[PreReviewDetail] = None
    created_at: Optional[str] = None
    verified_by: Optional[str] = None
    verified_at: Optional[str] = None
    reject_reason: Optional[str] = None
    deprecated_at: Optional[str] = None


def _related_chunk_ids(exp: Experience) -> List[str]:
    """从 exp.related_chunks 里取 chunk id（已是 JSON 数组字符串）。"""
    try:
        data = json.loads(exp.related_chunks or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, str)]


def _parse_pre_review(db, raw, chunk_meta: dict) -> Optional[PreReviewDetail]:
    """把 `evidence.pre_review` 转成审核包可用的明细。

    - 老候选（Day 17–19 的占位行）没有这个键 → 返 `None`，UI 按「未记录预审」处理；
    - 矛盾点的 chunk 不一定在 `related_chunks` 里（预审用**候选文本**检索，
      而 related_chunks 来自原问题）→ 单独补一次文档名与标题路径，查不到也不报错。
    """
    if not isinstance(raw, dict) or not raw:
        return None

    items = [item for item in (raw.get("contradicting") or []) if isinstance(item, dict)]
    unresolved = [
        item.get("chunk_id") for item in items
        if item.get("chunk_id") and not chunk_meta.get(item.get("chunk_id"))
    ]
    if unresolved:
        found = {
            chunk.id: chunk
            for chunk in db.query(Chunk).filter(Chunk.id.in_(unresolved)).all()
        }
        doc_ids = {c.document_id for c in found.values() if c.document_id}
        doc_names = {}
        if doc_ids:
            for doc_id, name in (
                db.query(Document.id, Document.name)
                .filter(Document.id.in_(doc_ids))
                .all()
            ):
                doc_names[doc_id] = name
        for chunk_id, chunk in found.items():
            chunk_meta[chunk_id] = (
                doc_names.get(chunk.document_id, ""),
                chunk.header_path or "",
            )

    contradicting = []
    for item in items:
        chunk_id = item.get("chunk_id") or ""
        doc_name, header_path = chunk_meta.get(chunk_id, ("", ""))
        contradicting.append(ContradictionRef(
            chunk_id=chunk_id,
            doc_name=doc_name,
            header_path=header_path,
            quote=item.get("quote") or "",
            reason=item.get("reason") or "",
        ))

    versions = raw.get("versions")
    policy = raw.get("policy")
    scores = raw.get("scores")
    hits = raw.get("rule_hits")
    degraded = raw.get("degraded_count")
    return PreReviewDetail(
        status=raw.get("status"),
        reason=raw.get("reason") or "",
        rule_hits=[h for h in (hits if isinstance(hits, list) else []) if isinstance(h, str)],
        conflict_status=raw.get("conflict_status") or "",
        contradicting=contradicting,
        degraded_count=degraded if isinstance(degraded, int) else 0,
        versions=versions if isinstance(versions, dict) else {},
        policy=policy if isinstance(policy, dict) else {},
        scores=scores if isinstance(scores, dict) else None,
    )


def build_review_packet(db, exp: Experience) -> ReviewPacket:
    """组装「审核包」：候选 + 原问题/回答 + 用户原文 + 关联片段原文 + 旧经验 + 比对详情。

    Day 19 的 trace 直接复用它（trace = 审核包 + status_changes 时间线）。
    原则：任何一条关联数据缺失都只标 missing，不让整个请求失败。
    """
    evidence = _parse_evidence(exp.evidence)

    # ---- 原问题 / 原回答（manual 路径没有）----
    question = answer = None
    if exp.qa_record_id:
        qa = db.query(QARecord).filter(QARecord.id == exp.qa_record_id).first()
        if qa is not None:
            question, answer = qa.question, qa.answer

    # ---- 关联片段：id → 原文；悬空 id 标 missing ----
    chunk_ids = _related_chunk_ids(exp)
    related_chunks: List[ChunkRef] = []
    chunk_meta: dict = {}      # chunk_id → (doc_name, header_path)，给预审矛盾点补来源
    if chunk_ids:
        found = {
            chunk.id: chunk
            for chunk in db.query(Chunk).filter(Chunk.id.in_(chunk_ids)).all()
        }
        doc_ids = {c.document_id for c in found.values() if c.document_id}
        doc_names = {}
        if doc_ids:
            for doc_id, name in (
                db.query(Document.id, Document.name)
                .filter(Document.id.in_(doc_ids))
                .all()
            ):
                doc_names[doc_id] = name
        for chunk_id in chunk_ids:
            chunk = found.get(chunk_id)
            if chunk is None:
                related_chunks.append(ChunkRef(chunk_id=chunk_id, missing=True))
            else:
                related_chunks.append(ChunkRef(
                    chunk_id=chunk.id,
                    doc_name=doc_names.get(chunk.document_id, ""),
                    header_path=chunk.header_path or "",
                    content=chunk.content or "",
                    status=chunk.status or "",
                ))
                chunk_meta[chunk.id] = (
                    doc_names.get(chunk.document_id, ""),
                    chunk.header_path or "",
                )

    # ---- 预审明细（Day 25）：矛盾原文 + 片段来源 ----
    pre_review_detail = _parse_pre_review(db, evidence.get("pre_review"), chunk_meta)

    # ---- 被比对的旧经验 ----
    target = None
    if exp.target_experience_id:
        old = (
            db.query(Experience)
            .filter(Experience.id == exp.target_experience_id)
            .first()
        )
        if old is None:
            target = TargetExperienceRef(
                experience_id=exp.target_experience_id, missing=True
            )
        else:
            target = TargetExperienceRef(
                experience_id=old.id,
                title=old.title or "",
                scope=old.scope or "",
                content=old.content or "",
                status=old.status or "",
            )

    # ---- 比对详情 ----
    compare = None
    raw_compare = evidence.get("compare")
    if isinstance(raw_compare, dict):
        matches: List[CompareMatch] = []
        for item in raw_compare.get("matches") or []:
            if not isinstance(item, dict):
                continue
            matches.append(CompareMatch(
                experience_id=item.get("experience_id") or "",
                similarity=item.get("similarity"),
                relation=item.get("relation"),
                same_item=item.get("same_item"),
                content_relation=item.get("content_relation"),
                reason=item.get("reason") or "",
            ))
        compare = CompareInfo(
            compare_version=raw_compare.get("compare_version"),
            similarity=raw_compare.get("similarity"),
            reason=raw_compare.get("reason") or "",
            compare_failed=bool(raw_compare.get("compare_failed")),
            matches=matches,
            has_conflict=any(m.relation == "conflict" for m in matches),
        )

    user_input = evidence.get("user_input")
    submitted_by = evidence.get("submitted_by")
    quotes = evidence.get("quotes")
    extract_version = evidence.get("extract_version")

    return ReviewPacket(
        experience_id=exp.id,
        title=exp.title or "",
        content=exp.content or "",
        scope=exp.scope or "",
        source=exp.source or "",
        status=exp.status or "",
        relation=exp.relation,
        needs_review=bool(exp.needs_review),
        confidence=exp.confidence,
        pre_review_status=exp.pre_review_status,
        pre_review_reason=exp.pre_review_reason,
        gap_id=exp.gap_id,
        qa_record_id=exp.qa_record_id,
        question=question,
        answer=answer,
        user_input=user_input if isinstance(user_input, str) else None,
        submitted_by=submitted_by if isinstance(submitted_by, str) else None,
        extract_version=extract_version if isinstance(extract_version, str) else None,
        quotes=[q for q in (quotes or []) if isinstance(q, str)]
        if isinstance(quotes, list) else [],
        related_chunks=related_chunks,
        target_experience=target,
        compare=compare,
        pre_review_detail=pre_review_detail,
        created_at=exp.created_at,
        verified_by=exp.verified_by,
        verified_at=exp.verified_at,
        reject_reason=exp.reject_reason,
        deprecated_at=exp.deprecated_at,
    )


@router.get("/experiences/{experience_id}", response_model=ReviewPacket)
def get_experience(experience_id: str):
    """审核包：审核台点开一条候选后需要的全部证据。"""
    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == experience_id).first()
        if exp is None:
            raise HTTPException(
                status_code=404, detail=f"没有找到经验条目：{experience_id}"
            )
        return build_review_packet(db, exp)
    finally:
        db.close()


# ---------------------------------------------------------------- trace（Day 19）


class StatusChangeRef(BaseModel):
    from_status: Optional[str] = None
    to_status: str
    trigger: Optional[str] = None
    operator: Optional[str] = None
    created_at: Optional[str] = None


class GapRef(BaseModel):
    """关联的缺口（来龙去脉的一部分）。缺口被删时只标 missing。"""

    gap_id: str
    question: str = ""
    reason: Optional[str] = None
    status: str = ""
    cluster_id: Optional[str] = None
    missing: bool = False


class TraceResponse(BaseModel):
    """trace = 审核包 + 状态变更时间线 + 关联缺口。

    只读接口：不修数据、**不补假日志**。新建的候选没有任何 status_changes，
    timeline 就是空列表（创建时间在 packet.created_at 里）。
    """

    packet: ReviewPacket
    timeline: List[StatusChangeRef] = []
    gap: Optional[GapRef] = None


@router.get("/experiences/{experience_id}/trace", response_model=TraceResponse)
def get_experience_trace(experience_id: str):
    """任意一条知识的来龙去脉：来源问答 + 证据 + 预审结果 + 全部状态变更。"""
    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == experience_id).first()
        if exp is None:
            raise HTTPException(
                status_code=404, detail=f"没有找到经验条目：{experience_id}"
            )

        packet = build_review_packet(db, exp)

        # 稳定排序：created_at 升序，同一时刻按 id（与 Day 13/18 的页面排序口径一致）
        changes = (
            db.query(StatusChange)
            .filter(StatusChange.experience_id == experience_id)
            .order_by(StatusChange.created_at.asc(), StatusChange.id.asc())
            .all()
        )
        timeline = [
            StatusChangeRef(
                from_status=change.from_status,
                to_status=change.to_status,
                trigger=change.trigger,
                operator=change.operator,
                created_at=change.created_at,
            )
            for change in changes
        ]

        gap = None
        if exp.gap_id:
            gap_row = (
                db.query(KnowledgeGap).filter(KnowledgeGap.id == exp.gap_id).first()
            )
            if gap_row is None:
                gap = GapRef(gap_id=exp.gap_id, missing=True)
            else:
                gap = GapRef(
                    gap_id=gap_row.id,
                    question=gap_row.question or "",
                    reason=gap_row.reason,
                    status=gap_row.status or "",
                    cluster_id=gap_row.cluster_id,
                )

        return TraceResponse(packet=packet, timeline=timeline, gap=gap)
    finally:
        db.close()


# ---------------------------------------------------------------- 审核动作（Day 18）


class ApproveRequest(BaseModel):
    operator: str


class RejectRequest(BaseModel):
    operator: str
    reason: str


class ReviewResponse(BaseModel):
    experience_id: str
    status: str
    operator: str
    trigger: str
    reject_reason: Optional[str] = None


def _require_operator(operator: Optional[str]) -> str:
    """审核人必填。不给默认值：否则验收时 8 条日志的 operator 全一样，等于没验证。"""
    value = (operator or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="审核人不能为空")
    return value


def _run_transition(
    experience_id: str,
    to_status: ExperienceStatus,
    trigger: Trigger,
    operator: str,
    reason: Optional[str] = None,
    enqueue_injection: bool = False,
) -> ReviewResponse:
    """唯一的状态写入口：全部交给 Day 16 的 transition()。

    `enqueue_injection=True`（仅 approve）：**同一个事务**里排一条回灌任务。
    要么「已经 verified 且任务已排队」，要么两件都不发生 —— 否则会出现
    「状态回滚了但任务已提交」，worker 会去回灌一条没通过审核的经验。

    **异常捕获顺序是坑**：IllegalTransition 继承自 ValueError。
    如果先捕 ValueError 返回 400，「对已通过的经验再点通过」会被错判成参数错误，
    而验收要求是 409（状态冲突）。所以必须是
    NotFound(404) → 409（IllegalTransition / InjectionRaceError）→ 400（ValueError）。
    """
    db = SessionLocal()
    try:
        exp = transition(
            db, experience_id, to_status, trigger, operator, reason=reason,
            # 要排回灌任务时由本函数统一提交，保证「迁移 + 任务」原子
            commit=not enqueue_injection,
        )
        if enqueue_injection:
            task = create_injection_task(
                db, exp.id, next_migration_seq(db, exp.id)
            )
            db.commit()
            logger.info(
                "已排队回灌：experience=%s key=%s", exp.id, task.injection_key
            )
        return ReviewResponse(
            experience_id=exp.id,
            status=exp.status,
            operator=operator,
            trigger=trigger.value,
            reject_reason=exp.reject_reason,
        )
    except InjectionRaceError as e:
        # 本事务已在 create_injection_task 里回滚（含 transition），别再读 exp
        raise HTTPException(
            status_code=409,
            detail=f"该候选正被另一个请求处理（回灌任务并发创建），请刷新后重试：{e}",
        ) from e
    except ExperienceNotFound:
        raise HTTPException(
            status_code=404, detail=f"没有找到经验条目：{experience_id}"
        ) from None
    except IllegalTransition as e:      # 含 ConcurrentModification；必须在 ValueError 之前
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:            # 参数错（空 operator、驳回缺原因等）
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        db.close()


@router.post("/experiences/{experience_id}/approve", response_model=ReviewResponse)
def approve_candidate(experience_id: str, req: ApproveRequest):
    """人工确认 → verified，并在**同一事务**里排一条回灌任务（Day 26）。

    relation=update/conflict 的候选也允许通过：旧经验的废弃在 worker 注入成功后处理
    （先写新的再废弃旧的，避免注入失败留下知识空窗，见 `app/injection/worker.py`）。
    """
    operator = _require_operator(req.operator)
    return _run_transition(
        experience_id,
        ExperienceStatus.VERIFIED,
        Trigger.MANUAL_REVIEW,
        operator,
        enqueue_injection=True,
    )


@router.post("/experiences/{experience_id}/reject", response_model=ReviewResponse)
def reject_candidate(experience_id: str, req: RejectRequest):
    """人工驳回 → rejected（终态）。驳回必须填原因（Day 18 要求）。"""
    operator = _require_operator(req.operator)
    reason = (req.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="驳回必须填写原因")
    return _run_transition(
        experience_id,
        ExperienceStatus.REJECTED,
        Trigger.REJECT,
        operator,
        reason=reason,
    )


# ---------------------------------------------------------------- 待复核（Day 29）


class ConfirmRequest(BaseModel):
    operator: str


class ConfirmResponse(BaseModel):
    experience_id: str
    status: str
    needs_review: bool
    operator: str


class DeprecateRequest(BaseModel):
    operator: str
    reason: str = ""


def _sync_experience_vector(db, exp: Experience, vector_store=None) -> None:
    """把经验当前状态写成**向量 metadata**（needs_review / verified_by 等）。

    Day 27 的降权与 prompt「待复核」标记读的都是经验集合的 metadata；
    只改数据库的话，清掉 `needs_review` 之后检索侧仍然当它待复核。
    """
    from app.injection.worker import _experience_payload

    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()
    vector_store.upsert_experiences(exp.kb_id, [_experience_payload(exp)])


@router.post("/experiences/{experience_id}/confirm", response_model=ConfirmResponse)
def confirm_experience(experience_id: str, req: ConfirmRequest):
    """人工复核后「维持 Verified」：只清 `needs_review`，**不改状态**。

    清标记必须同步向量 metadata（否则检索侧仍在降权、prompt 仍标待复核）。
    """
    operator = _require_operator(req.operator)
    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == experience_id).first()
        if exp is None:
            raise HTTPException(
                status_code=404, detail=f"没有找到经验条目：{experience_id}"
            )
        if exp.status != ExperienceStatus.VERIFIED.value:
            raise HTTPException(
                status_code=409,
                detail=f"只有 verified 经验需要复核（当前 {exp.status}）",
            )
        exp.needs_review = 0
        db.commit()
        _sync_experience_vector(db, exp)
        logger.info("维持 Verified（清待复核）：%s by %s", exp.id, operator)
        return ConfirmResponse(
            experience_id=exp.id,
            status=exp.status,
            needs_review=False,
            operator=operator,
        )
    finally:
        db.close()


@router.post("/experiences/{experience_id}/deprecate", response_model=ReviewResponse)
def deprecate_experience(experience_id: str, req: DeprecateRequest):
    """人工判定「依据的文档已过时」→ verified 转 deprecated，并从经验集合删除。

    必须走 `transition()`（Day 16 的唯一状态入口）：直接赋值会绕过白名单与
    `status_changes` 审计。删向量也是必须的——留着的话检索还能命中已废弃经验。

    已知缺口：`status_changes` 没有 reason 列，人工废弃的原因目前只进日志。
    """
    operator = _require_operator(req.operator)
    reason = (req.reason or "").strip()
    db = SessionLocal()
    try:
        exp = transition(
            db,
            experience_id,
            ExperienceStatus.DEPRECATED,
            Trigger.MANUAL_DEPRECATE,
            operator,
            commit=False,
        )
        db.commit()
        from app.index.vector_store import get_vector_store

        get_vector_store().delete_experiences(exp.kb_id, [exp.id])
        logger.warning("人工废弃经验：%s by %s reason=%s", exp.id, operator, reason or "-")
        return ReviewResponse(
            experience_id=exp.id,
            status=exp.status,
            operator=operator,
            trigger=Trigger.MANUAL_DEPRECATE.value,
        )
    except ExperienceNotFound:
        raise HTTPException(
            status_code=404, detail=f"没有找到经验条目：{experience_id}"
        ) from None
    except IllegalTransition as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        db.close()
