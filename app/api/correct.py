"""用户纠正接口（Day 14 实现，Day 17 迁到图 2）。

Day 17 起「提取 → 比对 → 预审占位 → 落库」全在 `app/graphs/candidate_graph.py`。
本接口只负责四件事：

1. 查问答记录（不存在 → 404）
2. 幂等短路：已有进行中的纠正候选 → 直接返回，**不进图**（省一次 LLM 调用）；
   并发兜底在图里的 save_candidate（撞部分唯一索引 → 回滚 → 回查）
3. 取 `related_chunks`（全部 top-k，不取 citations）与 `gap_id`（0 或 1 条，可为 None）
4. 调图，并把异常映射成 HTTP

异常映射：
    NothingExtractable → 422（是用户输入问题，不是服务端错误）
    ExtractionError    → 500（提取本身失败）
    其他 Exception     → 500

对外契约（响应字段 / 状态码 / 错误文案）与 Day 14 完全一致。
"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.db.models import Experience, KnowledgeGap, QARecord
from app.db.session import SessionLocal
from app.experiences.extract import ExtractionError, NothingExtractable
from app.graphs.candidate_graph import (
    find_active_correction as _find_active,
)
from app.graphs.candidate_graph import (
    run_candidate_graph,
)

router = APIRouter(prefix="/api", tags=["correction"])


class CorrectRequest(BaseModel):
    correct_answer: str


class CorrectResponse(BaseModel):
    experience_id: str
    title: str
    content: str
    gap_id: Optional[str] = None
    extract_version: str
    status: str  # candidate / verified（幂等命中时会看到已有候选的状态）
    created: bool  # False 表示命中了已有候选（幂等）


def stored_extract_version(evidence_json: Optional[str]) -> str:
    """从 evidence JSON 里读回「产出这条候选时的」提示词版本。

    幂等命中时必须返回存储的版本，而不是当前的 EXTRACT_VERSION——
    否则改了 prompt 之后，旧候选会被谎报成新版本，追溯就失效了。
    manual 来源（没过 LLM）存的是 null，这里返回空串。
    """
    try:
        value = json.loads(evidence_json or "{}").get("extract_version")
    except (json.JSONDecodeError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def serialize_candidate(exp: Experience, created: bool) -> CorrectResponse:
    """把 Experience 行转成接口响应（两个入口共用，保证字段一致）。"""
    return CorrectResponse(
        experience_id=exp.id,
        title=exp.title or "",
        content=exp.content,
        gap_id=exp.gap_id,
        extract_version=stored_extract_version(exp.evidence),
        status=exp.status,
        created=created,
    )


def run_graph_or_raise(payload: Dict[str, Any]) -> Dict[str, Any]:
    """跑图 2 并把异常翻译成 HTTP。图本身不吞异常（Day 11 的约定）。"""
    try:
        return run_candidate_graph(payload, session_factory=SessionLocal)
    except NothingExtractable:
        raise HTTPException(
            status_code=422,
            detail="纠正中没有可提取的明确事实，请写明具体的数字、条件或对象",
        ) from None
    except HTTPException:
        raise
    except ExtractionError as e:
        raise HTTPException(status_code=500, detail=f"候选提取失败：{e}") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"候选提取失败：{e}") from e


def _related_chunk_ids(qa_record: QARecord) -> List[str]:
    """本条问答检索到的全部 top-k chunk id（不是 citations）。

    用户纠正的往往正是「检索到了但没被引用」的那条，取少了 Day 29 的过时判断会漏。
    """
    if not qa_record.retrieved_chunks:
        return []
    try:
        payload = json.loads(qa_record.retrieved_chunks)
        return [
            r["chunk_id"] for r in payload.get("retrieved", []) if r.get("chunk_id")
        ]
    except (json.JSONDecodeError, AttributeError):
        return []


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
            return serialize_candidate(existing, False)

        # gap_id：本条问答触发的缺口（0 或 1 条）；full 回答被纠正时没有缺口 → None
        gap = (
            db.query(KnowledgeGap)
            .filter(KnowledgeGap.qa_record_id == record_id)
            .first()
        )

        payload = {
            "source": "correction",
            "kb_id": qa_record.kb_id,
            "qa_record_id": record_id,
            "gap_id": gap.id if gap else None,
            "related_chunks": _related_chunk_ids(qa_record),
            "question": qa_record.question,
            "answer": qa_record.answer or "",
            "user_input": correction,
            "submitted_by": "user",
        }
    finally:
        db.close()

    state = run_graph_or_raise(payload)

    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == state["experience_id"]).one()
        return serialize_candidate(exp, state.get("created", True))
    finally:
        db.close()
