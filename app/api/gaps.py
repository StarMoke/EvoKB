"""知识缺口接口（Day 13）：按簇聚合、可排序、可人工关闭。

口径（Day 11/12 定）：
- count = COUNT(*) GROUP BY cluster_id，**不读 knowledge_gaps.count 列**（那一列恒 1，历史遗留）
- 代表问题 = 簇内 created_at 最小（同时间按 id）的那条，不是最新（最新常是口语化问法，难读，
  且 Day 26 要拿代表问题重问，选最早更稳）
- reason 分布 = {"none": n, "partial": m} 字典，不取第一条（同一簇不同问法检索结果可能不同）
- 默认只出 open 簇，status 参数预留 resolved（Day 28 会标 resolved）
- 排序必须稳定：count DESC → created_at ASC → cluster_id ASC（否则同 count 顺序不定，页面会跳）
"""

from typing import Dict, List, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func

from app.db.enums import GapStatus
from app.db.models import KnowledgeGap
from app.db.session import SessionLocal

router = APIRouter(prefix="/api", tags=["gaps"])

# Day 13 只支持人工关闭；new_document / experience_injected 是 Day 26/28
_RESOLVED_BY_MANUAL = "manual"


class GapCluster(BaseModel):
    cluster_id: str
    representative_question: str
    count: int
    reason_distribution: Dict[str, int]
    status: str


class GapListResponse(BaseModel):
    items: List[GapCluster]
    total: int
    limit: int
    offset: int


@router.get("/gaps", response_model=GapListResponse)
def list_gaps(
    kb_id: str,
    status: Literal["open", "resolved"] = "open",
    limit: int = 50,
    offset: int = 0,
):
    """缺口列表：按簇聚合，count 降序（次级按最早出现时间升序），分页。"""
    if limit <= 0 or limit > 500:
        raise HTTPException(status_code=400, detail="limit 应在 1–500 之间")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")

    db = SessionLocal()
    try:
        base = db.query(KnowledgeGap).filter(
            KnowledgeGap.kb_id == kb_id,
            KnowledgeGap.status == status,
        )
        total = base.with_entities(KnowledgeGap.cluster_id).distinct().count()

        agg = (
            base.with_entities(
                KnowledgeGap.cluster_id,
                func.count(KnowledgeGap.id).label("cnt"),
                func.min(KnowledgeGap.created_at).label("first_seen"),
            )
            .group_by(KnowledgeGap.cluster_id)
            .order_by(
                func.count(KnowledgeGap.id).desc(),
                func.min(KnowledgeGap.created_at).asc(),
                KnowledgeGap.cluster_id.asc(),
            )
            .limit(limit)
            .offset(offset)
            .all()
        )

        items = []
        for cluster_id, cnt, _first_seen in agg:
            rep = (
                db.query(KnowledgeGap.question)
                .filter(
                    KnowledgeGap.cluster_id == cluster_id,
                    KnowledgeGap.status == status,
                )
                .order_by(KnowledgeGap.created_at.asc(), KnowledgeGap.id.asc())
                .first()
            )
            reason_rows = (
                db.query(KnowledgeGap.reason, func.count(KnowledgeGap.id))
                .filter(
                    KnowledgeGap.cluster_id == cluster_id,
                    KnowledgeGap.status == status,
                )
                .group_by(KnowledgeGap.reason)
                .all()
            )
            reason_dist = {reason or "unknown": n for reason, n in reason_rows}
            items.append(GapCluster(
                cluster_id=cluster_id,
                representative_question=rep[0] if rep else "",
                count=cnt,
                reason_distribution=reason_dist,
                status=status,
            ))
    finally:
        db.close()

    return GapListResponse(items=items, total=total, limit=limit, offset=offset)


class ResolveResponse(BaseModel):
    cluster_id: str
    resolved: int


@router.post("/gaps/{cluster_id}/resolve", response_model=ResolveResponse)
def resolve_gap(cluster_id: str):
    """人工关闭一个缺口簇：把该簇所有 open 的缺口标为 resolved（resolved_by=manual）。"""
    db = SessionLocal()
    try:
        rows = (
            db.query(KnowledgeGap)
            .filter(
                KnowledgeGap.cluster_id == cluster_id,
                KnowledgeGap.status == GapStatus.OPEN.value,
            )
            .all()
        )
        if not rows:
            raise HTTPException(status_code=404, detail="没有找到该缺口簇（或已解决）")
        n = len(rows)
        for r in rows:
            r.status = GapStatus.RESOLVED.value
            r.resolved_by = _RESOLVED_BY_MANUAL
        db.commit()
        return ResolveResponse(cluster_id=cluster_id, resolved=n)
    finally:
        db.close()
