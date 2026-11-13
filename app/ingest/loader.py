import hashlib
import uuid
from pathlib import Path
from typing import List, Tuple

from langchain_community.document_loaders import PyPDFLoader, Docx2txtLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.db.models import Document, Chunk, KnowledgeBase
from app.db.session import SessionLocal
from app.db.enums import DocumentStatus, ChunkStatus


def extract_text_from_file(file_path: str, file_type: str) -> List[str]:
    """从文件提取文本，按页或段落返回"""
    if file_type == "pdf":
        loader = PyPDFLoader(file_path)
    elif file_type in ["docx", "doc"]:
        loader = Docx2txtLoader(file_path)
    else:
        raise ValueError(f"不支持的文件类型: {file_type}")

    pages = loader.load()
    return [page.page_content for page in pages]


def split_by_structure(content: str, chunk_size: int = 800) -> List[Tuple[str, str]]:
    """
    按结构切分（简化版，Day 3 先用固定长度，Day 5 改为标题切分）
    返回 [(chunk_text, header_path), ...]
    """
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=100,
        separators=["\n\n", "\n", "。", "！", "？", " ", ""],
    )
    chunks = splitter.split_text(content)
    return [(chunk, "") for chunk in chunks]  # header_path 留空，Day 5 再完善


def ingest_document(kb_id: str, file_path: str, file_name: str) -> str:
    """
    摄取一个文档：提取 → 切分 → 入库
    返回 document_id
    """
    db = SessionLocal()
    try:
        # 1. 创建文档记录
        file_type = Path(file_path).suffix[1:]  # 去掉 .
        doc = Document(
            id=str(uuid.uuid4()),
            kb_id=kb_id,
            name=file_name,
            file_type=file_type,
            status=DocumentStatus.PENDING.value,
        )
        db.add(doc)
        db.commit()

        # 2. 提取文本
        pages = extract_text_from_file(file_path, file_type)
        full_text = "\n\n".join(pages)

        # 3. 切分
        chunks_data = split_by_structure(full_text)

        # 4. 入库
        for idx, (chunk_text, header_path) in enumerate(chunks_data):
            content_hash = hashlib.sha256(chunk_text.encode()).hexdigest()
            chunk = Chunk(
                id=str(uuid.uuid4()),
                document_id=doc.id,
                content=chunk_text,
                content_hash=content_hash,
                header_path=header_path,
                sequence=idx,
                status=ChunkStatus.ACTIVE.value,
            )
            db.add(chunk)

        # 5. 更新文档状态
        doc.status = DocumentStatus.READY.value
        db.commit()

        return doc.id
    except Exception as e:
        db.rollback()
        if doc:
            doc.status = DocumentStatus.FAILED.value
            db.commit()
        raise e
    finally:
        db.close()