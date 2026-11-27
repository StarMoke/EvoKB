"""回灌任务查询接口（Day 26，设计文档 §6.4）。

只读接口：任务在 `approve` 时**同事务**产生，由 `scripts/run_injection_worker.py`
执行。放这个接口是为了排查「经验通过了、检索里却没有」这类问题 ——
第一步永远是看任务是 pending / running / failed，而不是去翻 Chroma。
"""

from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.db.enums import InjectionStatus
from app.db.models import Experience, InjectionTask
from app.db.session import SessionLocal

router = APIRouter(prefix="/api", tags=["injection"])


class InjectionTaskItem(BaseModel):
    task_id: str
    experience_id: str
    injection_key: str
    status: str
    retry_count: int
    title: str = ""                    # 便于直接看出是哪条知识
    experience_status: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class InjectionTaskListResponse(BaseModel):
    items: List[InjectionTaskItem]
    total: int


class RunPendingResponse(BaseModel):
    stats: dict


@router.post("/injection-tasks/run", response_model=RunPendingResponse)
def run_pending_tasks():
    """在当前应用进程里把 pending 回灌任务跑一遍（Day 30，演示/运维用）。

    为什么需要它：Chroma 的 HNSW 索引是**进程内缓存**（ADR 0012 后果 2）。
    独立进程跑 `scripts/run_injection_worker.py` 写入的经验，常驻 API 进程看不到，
    必须重启 API 才能检索到。这个端点让回灌在**同一进程**里发生，写完立即可检索。

    同步执行、会阻塞（每条任务含嵌入 + 可能的缺口重问）：演示/少量积压用它；
    批量回灌仍用独立 worker，避免长时间占住 web 进程。
    """
    from app.db.session import SessionLocal
    from app.injection.worker import process_pending_tasks

    stats = process_pending_tasks(session_factory=SessionLocal)
    return RunPendingResponse(stats=stats)


@router.get("/injection-tasks", response_model=InjectionTaskListResponse)
def list_injection_tasks(
    kb_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
):
    """回灌任务列表（按创建时间倒序）。kb_id 通过 experiences 关联过滤。"""
    if status is not None:
        try:
            status = InjectionStatus(status).value
        except ValueError:
            raise HTTPException(
                status_code=400, detail=f"未知的任务状态：{status}"
            ) from None
    if limit <= 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit 应在 1–200 之间")

    db = SessionLocal()
    try:
        query = db.query(InjectionTask)
        if kb_id is not None:
            query = query.join(Experience, Experience.id == InjectionTask.experience_id).filter(
                Experience.kb_id == kb_id
            )
        if status is not None:
            query = query.filter(InjectionTask.status == status)
        rows = query.order_by(
            InjectionTask.created_at.desc(), InjectionTask.id.desc()
        ).limit(limit).all()

        # 一条经验标题批量取，避免 N+1
        exp_ids = list({r.experience_id for r in rows})
        info = {}
        if exp_ids:
            for exp_id, title, exp_status in (
                db.query(Experience.id, Experience.title, Experience.status)
                .filter(Experience.id.in_(exp_ids))
                .all()
            ):
                info[exp_id] = (title or "", exp_status)

        items = [
            InjectionTaskItem(
                task_id=row.id,
                experience_id=row.experience_id,
                injection_key=row.injection_key,
                status=row.status or "",
                retry_count=row.retry_count or 0,
                title=info.get(row.experience_id, ("", None))[0],
                experience_status=info.get(row.experience_id, ("", None))[1],
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
        return InjectionTaskListResponse(items=items, total=len(items))
    finally:
        db.close()
