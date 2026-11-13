import uuid
import shutil
from pathlib import Path
from typing import List

from fastapi import APIRouter, UploadFile, HTTPException
from pydantic import BaseModel

from app.db.models import KnowledgeBase
from app.db.session import SessionLocal
from app.ingest.loader import ingest_document
from app.index.vector_store import VectorStore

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
    upload_dir = Path("D:/evokb/uploads")
    upload_dir.mkdir(exist_ok=True)

    file_path = upload_dir / file.filename
    with file_path.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    try:
        # 摄取文档
        doc_id = ingest_document(kb_id, str(file_path), file.filename)

        # 添加到向量库
        db = SessionLocal()
        try:
            from app.db.models import Chunk
            chunks = db.query(Chunk).filter(Chunk.document_id == doc_id).all()

            vector_store = VectorStore()
            vector_store.add_chunks(kb_id, [
                {
                    "id": c.id,
                    "content": c.content,
                    "metadata": {
                        "document_id": c.document_id,
                        "sequence": c.sequence
                    }
                }
                for c in chunks
            ])
        finally:
            db.close()

        return {"document_id": doc_id, "status": "ready"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        file_path.unlink(missing_ok=True)  # 删除临时文件