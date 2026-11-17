"""用户纠正接口（Day 14）：POST /api/ask/{record_id}/correct → 候选知识。

只来自可信来源（用户纠正）。关键规则：
- related_chunks 取 retrieved（全部 top-k），不取 citations
- gap_id 按 qa_record_id 查（0 或 1 条）；full 回答被纠正时 gap_id=None，不拒绝
- 幂等：同一条 qa_record 已有 correction 候选，直接返回它
- 失败不留半条：LLM 提取失败 → 整条不写，返回 500
- relation 不在本日填（Day 15 比对后填）
"""

import json
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.db.models import Experience, KnowledgeGap, QARecord
from app.db.session import SessionLocal
from app.experiences.extract import EXTRACT_VERSION, extract_candidate
from app.llm.client import get_llm

router = APIRouter(prefix="/api", tags=["correction"])

class CorrectRequest(BaseModel):
    correct_answer: str

class CorrectResponse(BaseModel):
    experience_id: str
    title: str
    content: str
    gap_id: Optional[str] = None
    extract_version: str
    created: bool  # False 表示命中了已有候选（幂等）

@router.post("/ask/{record_id}/correct", response_model=CorrectResponse)
def correct(record_id: str, req: CorrectRequest):
    correction = (req.correct_answer or "").strip()
    if not correction:
        raise HTTPException(status_code=400, detail="纠正内容不能为空")  # ← 空串前后端都拦

    db = SessionLocal()
    try:
        qa_record = db.query(QARecord).filter(QARecord.id == record_id).first()
        if qa_record is None:
            raise HTTPException(status_code=404, detail="没有找到这条问答记录")

        # 幂等：同一条问答已有 correction 候选 → 直接返回第一次的结果  ← 理解点2
        existing = db.query(Experience).filter(
            Experience.qa_record_id == record_id,
            Experience.source == "correction",
        ).first()
        if existing is not None:
            return CorrectResponse(
                experience_id=existing.id, title=existing.title or "",
                content=existing.content, gap_id=existing.gap_id,
                extract_version=EXTRACT_VERSION, created=False,
            )

        # related_chunks = 全部 top-k 的 chunk id（retrieved），不是 citations  ← 理解点1
        related_chunk_ids = []
        if qa_record.retrieved_chunks:
            try:
                payload = json.loads(qa_record.retrieved_chunks)
                related_chunk_ids = [
                    r["chunk_id"] for r in payload.get("retrieved", []) if r.get("chunk_id")
                ]
            except (json.JSONDecodeError, AttributeError):
                related_chunk_ids = []

        # gap_id：本条问答触发的缺口（0 或 1 条）；full 回答被纠正时没有缺口 → None  ← 理解点3
        gap = db.query(KnowledgeGap).filter(KnowledgeGap.qa_record_id == record_id).first()

        # 提取候选；失败 → 整条不写，返回 500  ← 理解点4
        try:
            candidate = extract_candidate(
                qa_record.question, qa_record.answer or "", correction, get_llm()
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"候选提取失败：{e}") from e

        exp = Experience(
            id=str(uuid.uuid4()),
            kb_id=qa_record.kb_id,
            gap_id=gap.id if gap else None,
            qa_record_id=record_id,
            title=candidate.title,
            content=candidate.content,
            source="correction",
            relation=None,  # Day 15 比对后才填，这里不猜
            status="candidate",
            scope=candidate.scope,
            evidence=json.dumps(
                {"extract_version": EXTRACT_VERSION, "quotes": candidate.evidence},
                ensure_ascii=False,
            ),
            related_chunks=json.dumps(related_chunk_ids),
        )
        db.add(exp)
        db.commit()
        return CorrectResponse(
            experience_id=exp.id, title=exp.title, content=exp.content,
            gap_id=exp.gap_id, extract_version=EXTRACT_VERSION, created=True,
        )
    finally:
        db.close()
