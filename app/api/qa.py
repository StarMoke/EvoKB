from typing import List, Optional

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import settings
from app.rag.qa import get_engine

router = APIRouter(prefix="/api", tags=["qa"])


class AskRequest(BaseModel):
    kb_id: str
    question: str
    top_k: int = 5


class Citation(BaseModel):
    ref: int
    chunk_id: str
    doc_name: str = ""
    header_path: str = ""
    similarity: float = 0.0
    snippet: str = ""
    source: str = ""
    # 经验引用（Day 27）：source=experience 时才有值，界面要显示「经验 #id / 审核人 / 时间」
    experience_id: Optional[str] = None
    verified_by: Optional[str] = None
    verified_at: Optional[str] = None
    needs_review: bool = False



class AskResponse(BaseModel):
    answer: str
    citations: List[Citation]
    confidence: int
    is_gap: bool
    # full 完整 / partial 只答了一部分 / none 资料里没有；partial 和 none 都算缺口
    answer_status: str = "full"
    # 检索置信度低于配置里的阈值。只用来给前端提示，不参与缺口判定（相似度区分不开缺口，见 Day 5/7）
    low_confidence: bool = False
    # 本条问答记录的 id（Day 14 纠正接口 /api/ask/{record_id}/correct 用）
    record_id: str


@router.post("/ask", response_model=AskResponse)
def ask(req: AskRequest):
    """RAG 问答"""
    engine = get_engine()  # 进程内共享，不要每个请求重建（会重新加载嵌入模型）
    result = engine.ask(req.kb_id, req.question, req.top_k)

    return AskResponse(
        answer=result["answer"],
        citations=[Citation(**c) for c in result["citations"]],
        confidence=result["confidence"],
        is_gap=result["is_gap"],
        answer_status=result["answer_status"],
        low_confidence=result["confidence"] < settings.low_confidence_threshold,
        record_id=result["record_id"],
    )
