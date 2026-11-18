"""用户纠正接口（Day 14）：POST /api/ask/{record_id}/correct → 候选知识。

只来自可信来源（用户纠正）。关键规则：
- related_chunks 取 retrieved（全部 top-k），不取 citations
- gap_id 按 qa_record_id 查（0 或 1 条）；full 回答被纠正时 gap_id=None，不拒绝
- 幂等：同一条问答「已有一条进行中（candidate/verified）的 correction 候选」→ 直接返回它；
  被驳回（rejected）或过时（deprecated）的不算命中，允许重新纠正
- 幂等靠「应用层先查 + 数据库部分唯一索引」双保险：并发撞索引时回滚并返回已有的那条
- 失败不留半条：LLM 提取失败 → 整条不写，返回 500；
  纠正里没有可提取事实 → 422（是用户输入问题，不是服务端错误）
- relation 不在本日填（Day 15 比对后填）
"""

import json
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from app.db.models import Experience, KnowledgeGap, QARecord
from app.db.session import SessionLocal
from app.experiences.extract import (
    EXTRACT_VERSION,
    ExtractionError,
    NothingExtractable,
    ensure_extractable,
    extract_candidate,
)
from app.llm.client import get_llm

router = APIRouter(prefix="/api", tags=["correction"])

# 「进行中」的候选：被驳回/过时后可以重新纠正
ACTIVE_STATUSES = ("candidate", "verified")
# 与 experiences.title 的列宽一致（String(500)）
TITLE_MAX = 500


class CorrectRequest(BaseModel):
    correct_answer: str


class CorrectResponse(BaseModel):
    experience_id: str
    title: str
    content: str
    gap_id: Optional[str] = None
    extract_version: str
    status: str  # candidate / verified（幂等命中时会话会看到已有候选的状态）
    created: bool  # False 表示命中了已有候选（幂等）


def _find_active(db, record_id: str) -> Optional[Experience]:
    """这条问答当前进行中的 correction 候选（rejected/deprecated 不算）。"""
    return (
        db.query(Experience)
        .filter(
            Experience.qa_record_id == record_id,
            Experience.source == "correction",
            Experience.status.in_(ACTIVE_STATUSES),
        )
        .first()
    )


def _stored_version(evidence_json: Optional[str]) -> str:
    """从 evidence JSON 里读回「产出这条候选时的」提示词版本。

    幂等命中时必须返回存储的版本，而不是当前的 EXTRACT_VERSION——
    否则改了 prompt 之后，旧候选会被谎报成新版本，追溯就失效了。
    """
    try:
        value = json.loads(evidence_json or "{}").get("extract_version")
    except (json.JSONDecodeError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def _to_response(exp: Experience, created: bool) -> CorrectResponse:
    return CorrectResponse(
        experience_id=exp.id,
        title=exp.title or "",
        content=exp.content,
        gap_id=exp.gap_id,
        extract_version=_stored_version(exp.evidence),
        status=exp.status,
        created=created,
    )


@router.post("/ask/{record_id}/correct", response_model=CorrectResponse)
def correct(record_id: str, req: CorrectRequest):
    correction = (req.correct_answer or "").strip()
    if not correction:
        raise HTTPException(status_code=400, detail="纠正内容不能为空")

    db = SessionLocal()
    try:
        qa_record = db.query(QARecord).filter(QARecord.id == record_id).first()
        if qa_record is None:
            raise HTTPException(status_code=404, detail="没有找到这条问答记录")

        existing = _find_active(db, record_id)
        if existing is not None:
            return _to_response(existing, False)

        # related_chunks = 全部 top-k 的 chunk id（retrieved），不是 citations
        related_chunk_ids = []
        if qa_record.retrieved_chunks:
            try:
                payload = json.loads(qa_record.retrieved_chunks)
                related_chunk_ids = [
                    r["chunk_id"]
                    for r in payload.get("retrieved", [])
                    if r.get("chunk_id")
                ]
            except (json.JSONDecodeError, AttributeError):
                related_chunk_ids = []

        # gap_id：本条问答触发的缺口（0 或 1 条）；full 回答被纠正时没有缺口 → None
        gap = (
            db.query(KnowledgeGap)
            .filter(KnowledgeGap.qa_record_id == record_id)
            .first()
        )

        # 提取候选；失败 → 整条不写
        try:
            candidate = extract_candidate(
                qa_record.question, qa_record.answer or "", correction, get_llm()
            )
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"候选提取失败：{e}"
            ) from e

        # 第二道闸门：结果是否真的含事实（模型可能 extractable=true 但正文是占位词）
        try:
            ensure_extractable(candidate)
        except NothingExtractable:
            raise HTTPException(
                status_code=422,
                detail="纠正中没有可提取的明确事实，请写明具体的数字、条件或对象",
            ) from None
        except ExtractionError as e:
            raise HTTPException(
                status_code=500, detail=f"候选提取失败：{e}"
            ) from e

        exp = Experience(
            id=str(uuid.uuid4()),
            kb_id=qa_record.kb_id,
            gap_id=gap.id if gap else None,
            qa_record_id=record_id,
            title=(candidate.title or "")[:TITLE_MAX],
            content=candidate.content,
            source="correction",
            relation=None,  # Day 15 比对后才填，这里不猜
            status="candidate",
            scope=candidate.scope,
            evidence=json.dumps(
                {
                    "extract_version": EXTRACT_VERSION,
                    # 用户纠正原文（§4.3 要求留原证据；Day 18 审核台展示、Day 23 证据核对都要用）
                    "user_input": correction,
                    "quotes": candidate.evidence,
                },
                ensure_ascii=False,
            ),
            related_chunks=json.dumps(related_chunk_ids),
        )
        db.add(exp)
        try:
            db.commit()
        except IntegrityError:
            # 并发下两个请求都通过了 _find_active，部分唯一索引兜住第二条
            db.rollback()
            existing = _find_active(db, record_id)
            if existing is None:
                raise
            return _to_response(existing, False)

        return _to_response(exp, True)
    finally:
        db.close()
