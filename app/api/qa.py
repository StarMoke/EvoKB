from typing import List

from fastapi import APIRouter
from pydantic import BaseModel

from app.rag.qa import RAGEngine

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


@router.post("/ask", response_model=AskResponse)
def ask(req: AskRequest):
    """RAG 问答"""
    engine = RAGEngine()
    result = engine.ask(req.kb_id, req.question, req.top_k)

    return AskResponse(
        answer=result["answer"],
        citations=[Citation(**c) for c in result["citations"]],
        confidence=result["confidence"],
        is_gap=result["is_gap"]
    )
