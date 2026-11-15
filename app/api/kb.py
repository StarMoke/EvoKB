import re
import shutil
import uuid
from pathlib import Path, PureWindowsPath
from typing import List, Optional

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import func

from app.config import settings
from app.db.models import Document, KnowledgeBase
from app.db.session import SessionLocal
from app.index.vector_store import get_vector_store
from app.ingest.loader import ingest_document

router = APIRouter(prefix="/api", tags=["knowledge_base"])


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


@router.post("/kb/{kb_id}/documents")
def upload_document(kb_id: str, file: UploadFile):
    """上传文档

    用普通 def 而不是 async def：下面全是同步的重活（读写文件、解析、向量化），
    async def 会在事件循环里直接执行、卡住整个服务；普通 def 由 FastAPI 放进线程池。
    """
    # 文件名来自客户端，不可信：先清理，再校验（要在 try 之外，否则 400 会被包成 500）
    safe_name = safe_upload_name(file.filename)

    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    # 磁盘上加唯一前缀：同名文件并发上传互不覆盖；文档名仍用清理后的原名
    file_path = upload_dir / f"{uuid.uuid4().hex}_{safe_name}"
    if file_path.resolve().parent != upload_dir.resolve():
        raise HTTPException(status_code=400, detail="文件名无效")

    try:
        # 保存到临时目录（放进 try，写入中途失败也能清理）
        with file_path.open("wb") as f:
            shutil.copyfileobj(file.file, f)

        # 摄取文档
        doc_id = ingest_document(kb_id, str(file_path), safe_name)

        # 写入向量库（统一路径：回写 vector_id、metadata 补 header_path）
        chunk_count = get_vector_store().add_document_chunks(kb_id, doc_id)

        return {"document_id": doc_id, "status": "ready", "chunks": chunk_count}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        file_path.unlink(missing_ok=True)  # 删除临时文件