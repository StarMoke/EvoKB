import logging
import re
import uuid
from pathlib import Path, PureWindowsPath
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import func

from app.config import settings
from app.db.enums import ChunkStatus
from app.db.models import Chunk, Document, KnowledgeBase
from app.db.session import SessionLocal
from app.docupdate.handlers import run_post_ingest_handlers
from app.docupdate.versioning import flag_related_experiences
from app.index.vector_store import get_vector_store
from app.ingest.loader import ingest_document

router = APIRouter(prefix="/api", tags=["knowledge_base"])

logger = logging.getLogger(__name__)


def allowed_extensions() -> set:
    return {e.strip().lower() for e in settings.allowed_upload_ext.split(",") if e.strip()}


def _check_upload_type(name: str) -> None:
    """扩展名白名单。415 而不是 400：文件名本身没问题，是类型不支持。"""
    ext = Path(name).suffix.lower()
    allowed = allowed_extensions()
    if ext not in allowed:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型 {ext or '（无扩展名）'}；允许：{'、'.join(sorted(allowed))}",
        )


def _save_with_limit(source, dst: Path) -> int:
    """边写边计数，超限删文件并 413。

    为什么不先查 `UploadFile.size` 再保存：size 是客户端声明的（也可能为空），
    真卡住内存/磁盘的是实际字节数。1MB 一片地读，超限立刻停，不会把大文件先落完盘。
    """
    max_bytes = max(0, int(settings.max_upload_mb)) * 1024 * 1024
    written = 0
    with dst.open("wb") as fh:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if max_bytes and written > max_bytes:
                fh.close()
                dst.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"文件超过 {settings.max_upload_mb} MB 限制",
                )
            fh.write(chunk)
    return written


class CreateKBRequest(BaseModel):
    name: str
    description: str = ""


class CreateKBResponse(BaseModel):
    kb_id: str
    name: str


def safe_upload_name(raw: Optional[str]) -> str:
    """只保留文件名本身：去掉任何目录部分（兼容 / 与 \\），去掉控制字符，拒绝空名与 . / .."""
    name = PureWindowsPath(raw or "").name  # PureWindowsPath 同时把 / 和 \\ 当分隔符
    name = re.sub(r"[\x00-\x1f]", "", name).strip()
    if name in ("", ".", ".."):
        raise HTTPException(status_code=400, detail="文件名无效")
    return name


class KBInfo(BaseModel):
    kb_id: str
    name: str
    description: str = ""
    document_count: int = 0


@router.get("/kb", response_model=List[KBInfo])
def list_kbs():
    """知识库列表（按创建时间升序，问答页用它让人选知识库）"""
    db = SessionLocal()
    try:
        counts = dict(
            db.query(Document.kb_id, func.count(Document.id)).group_by(Document.kb_id).all()
        )
        rows = db.query(KnowledgeBase).order_by(KnowledgeBase.created_at).all()
        return [
            KBInfo(kb_id=kb.id, name=kb.name, description=kb.description or "",
                   document_count=counts.get(kb.id, 0))
            for kb in rows
        ]
    finally:
        db.close()


@router.post("/kb", response_model=CreateKBResponse)
def create_kb(req: CreateKBRequest):
    """创建知识库"""
    db = SessionLocal()
    try:
        kb = KnowledgeBase(
            id=str(uuid.uuid4()),
            name=req.name,
            description=req.description
        )
        db.add(kb)
        db.commit()
        return CreateKBResponse(kb_id=kb.id, name=kb.name)
    finally:
        db.close()


def _post_ingest_handlers(kb_id: str, doc_id: str) -> None:
    """入库后处理（后台任务）：**独立 session**，吞掉一切异常。

    不能用请求的 session：请求结束后它已关闭，后台任务拿到的是死会话。
    也不能让异常冒出去：文档已经入库且可检索（既成事实），报错只会让用户
    以为上传失败、重复上传同一份文档。
    """
    db = SessionLocal()
    try:
        stats = run_post_ingest_handlers(db, kb_id, doc_id)
        logger.info("入库后处理完成：doc=%s stats=%s", doc_id, stats)
    except Exception:  # noqa: BLE001
        logger.exception("入库后处理失败（不影响上传）：kb=%s doc=%s", kb_id, doc_id)
    finally:
        db.close()


@router.post("/kb/{kb_id}/documents")
def upload_document(kb_id: str, file: UploadFile, background_tasks: BackgroundTasks):
    """上传文档

    用普通 def 而不是 async def：下面全是同步的重活（读写文件、解析、向量化），
    async def 会在事件循环里直接执行、卡住整个服务；普通 def 由 FastAPI 放进线程池。
    """
    # 文件名来自客户端，不可信：先清理，再校验（要在 try 之外，否则 400 会被包成 500）
    safe_name = safe_upload_name(file.filename)
    _check_upload_type(safe_name)

    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    # 磁盘上加唯一前缀：同名文件并发上传互不覆盖；文档名仍用清理后的原名
    file_path = upload_dir / f"{uuid.uuid4().hex}_{safe_name}"
    if file_path.resolve().parent != upload_dir.resolve():
        raise HTTPException(status_code=400, detail="文件名无效")

    try:
        # 保存到临时目录（放进 try，写入中途失败也能清理）
        _save_with_limit(file.file, file_path)

        # 摄取文档
        doc_id = ingest_document(kb_id, str(file_path), safe_name)

        # 写入向量库（统一路径：回写 vector_id、metadata 补 header_path）
        chunk_count = get_vector_store().add_document_chunks(kb_id, doc_id)

        # 后处理放到响应之后：重问缺口是「每个缺口一次 LLM」，卡在上传里不可接受。
        # 失败只记日志（见 _post_ingest_handlers），不影响本次上传结果。
        background_tasks.add_task(_post_ingest_handlers, kb_id=kb_id, doc_id=doc_id)

        return {"document_id": doc_id, "status": "ready", "chunks": chunk_count}
    except HTTPException:
        # 415（类型）/413（超限）/400（文件名）是**有意抛出**的，不能被下面的 500 吞掉
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        file_path.unlink(missing_ok=True)  # 删除临时文件


# ---------------------------------------------------------------- 文档列表 / 删除


class DocumentInfo(BaseModel):
    document_id: str
    name: str
    doc_key: Optional[str] = None
    version: int = 1
    file_type: Optional[str] = None
    status: Optional[str] = None
    chunks: int = 0
    chunks_active: int = 0
    chunks_pending_review: int = 0
    created_at: Optional[str] = None


@router.get("/kb/{kb_id}/documents", response_model=List[DocumentInfo])
def list_documents(kb_id: str):
    """知识库里的文档列表（含版本与 chunk 状态统计）。

    排序按 `doc_key, version`：同一份制度的不同版本会排在一起，方便看「哪几份有 v2」。
    知识库不存在返回 404，而不是空列表——前端拿空列表会误以为「库是空的」。
    """
    db = SessionLocal()
    try:
        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
        if kb is None:
            raise HTTPException(status_code=404, detail=f"没有找到知识库：{kb_id}")

        docs = (
            db.query(Document)
            .filter(Document.kb_id == kb_id)
            .order_by(Document.doc_key, Document.version)
            .all()
        )
        rows = (
            db.query(Chunk.document_id, Chunk.status, func.count(Chunk.id))
            .filter(Chunk.document_id.in_([d.id for d in docs] or [""]))
            .group_by(Chunk.document_id, Chunk.status)
            .all()
        )
        counts: dict = {}
        for doc_id, status, n in rows:
            counts.setdefault(doc_id, {})[status or "unknown"] = n

        out = []
        for doc in docs:
            per = counts.get(doc.id, {})
            out.append(DocumentInfo(
                document_id=doc.id,
                name=doc.name,
                doc_key=doc.doc_key,
                version=doc.version or 1,
                file_type=doc.file_type,
                status=doc.status,
                chunks=sum(per.values()),
                chunks_active=per.get(ChunkStatus.ACTIVE.value, 0),
                chunks_pending_review=per.get(ChunkStatus.PENDING_REVIEW.value, 0),
                created_at=doc.created_at,
            ))
        return out
    finally:
        db.close()


class DeleteDocumentResponse(BaseModel):
    document_id: str
    name: str
    chunks_deleted: int
    experiences_flagged: List[str] = []


@router.delete("/documents/{doc_id}", response_model=DeleteDocumentResponse)
def delete_document(doc_id: str):
    """删除一份文档（连同它的 chunk 与向量）。

    **顺序是刻意的**：
    1. 先删向量（Chroma）。向量是可以从 SQLite 重建的派生数据，先删它最安全；
       反过来的话，Chroma 删失败就会留下孤儿向量——那是唯一重建不出来的状态。
    2. 再删 SQLite 行（`documents` 删除时 chunk 靠关系级联一起删）。
    3. 最后把 `related_chunks` 引用过这些片段的经验置 `needs_review`：
       知识本身不删（它可能仍然对，只是依据没了），交给人在审核台复核。

    上传时临时文件已经删掉了，所以这里不用处理磁盘文件。
    """
    db = SessionLocal()
    try:
        doc = db.query(Document).filter(Document.id == doc_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail=f"没有找到文档：{doc_id}")

        kb_id, name = doc.kb_id, doc.name
        chunk_ids = [cid for (cid,) in db.query(Chunk.id).filter(Chunk.document_id == doc_id)]

        store = get_vector_store()
        if chunk_ids:
            store.delete_chunks(kb_id, chunk_ids)   # 1) 向量（先删，可重建）

        db.delete(doc)                          # 2) 行（chunk 级联）
        db.commit()

        flagged: List[str] = []
        if chunk_ids:
            try:
                # 3) 依据片段没了的经验 → 待复核（复用 Day 29 的传导逻辑，会同步向量 metadata）
                result = flag_related_experiences(db, store, kb_id, chunk_ids)
                flagged = list(result.get("flagged") or [])
            except Exception:  # noqa: BLE001 —— 文档已删，标记失败不能反悔
                logger.exception("删除文档后标记相关经验失败：doc=%s", doc_id)

        return DeleteDocumentResponse(
            document_id=doc_id, name=name, chunks_deleted=len(chunk_ids),
            experiences_flagged=flagged,
        )
    finally:
        db.close()