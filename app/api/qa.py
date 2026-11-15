from typing import List

from fastapi import APIRouter
from pydantic import BaseModel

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



class AskResponse(BaseModel):
    answer: str
    citations: List[Citation]
    confidence: int
    is_gap: bool
    # full 完整 / partial 只答了一部分 / none 资料里没有；partial 和 none 都算缺口
    answer_status: str = "full"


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
    )
