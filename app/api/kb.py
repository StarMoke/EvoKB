import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel

from app.config import settings
from app.db.models import KnowledgeBase
from app.db.session import SessionLocal
from app.index.vector_store import VectorStore
from app.ingest.loader import ingest_document

router = APIRouter(prefix="/api", tags=["knowledge_base"])


class CreateKBRequest(BaseModel):
    name: str
    description: str = ""


class CreateKBResponse(BaseModel):
    kb_id: str
    name: str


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
async def upload_document(kb_id: str, file: UploadFile):
    """上传文档"""
    # 保存文件到临时目录
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    file_path = upload_dir / file.filename
    with file_path.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    try:
        # 摄取文档
        doc_id = ingest_document(kb_id, str(file_path), file.filename)

        # 写入向量库（统一路径：回写 vector_id、metadata 补 header_path）
        vector_store = VectorStore()
        chunk_count = vector_store.add_document_chunks(kb_id, doc_id)

        return {"document_id": doc_id, "status": "ready", "chunks": chunk_count}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        file_path.unlink(missing_ok=True)  # 删除临时文件