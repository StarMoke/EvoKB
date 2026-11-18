"""经验接口（Day 17 起）：管理员补充候选。

`POST /api/experiences` 走**同一张图 2**（`source=manual`），与用户纠正共享
比对、预审占位、落库的全部逻辑；区别只在 extract 节点：管理员给的是结构化内容，
直接透传、不调 LLM。

审核接口（`approve` / `reject`）是 Day 18，trace 是 Day 19，本文件暂不提供。
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.correct import CorrectResponse, run_graph_or_raise, serialize_candidate
from app.db.models import Experience, KnowledgeBase
from app.db.session import SessionLocal

router = APIRouter(prefix="/api", tags=["experiences"])


class ManualCandidateRequest(BaseModel):
    kb_id: str
    title: str
    content: str
    scope: str = "全员"        # 没填就是全员（与提取 prompt 的默认保持一致）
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
        exists = (
            db.query(KnowledgeBase).filter(KnowledgeBase.id == req.kb_id).first()
        )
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
