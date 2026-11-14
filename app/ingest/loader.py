import hashlib
import uuid
from pathlib import Path
from typing import List, Tuple

from langchain_community.document_loaders import Docx2txtLoader, PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import func

from app.db.enums import ChunkStatus, DocumentStatus
from app.db.models import Chunk, Document
from app.db.session import SessionLocal
from app.ingest.doc_key import parse_doc_key
from app.ingest.splitter import is_markdown, split_markdown_by_headers


def extract_text_from_file(file_path: str, file_type: str) -> List[str]:
    """从文件提取文本，按页或段落返回"""
    if file_type == "pdf":
        loader = PyPDFLoader(file_path)
        pages = loader.load()
        return [page.page_content for page in pages]
    elif file_type in ["docx", "doc"]:
        loader = Docx2txtLoader(file_path)
        pages = loader.load()
        return [page.page_content for page in pages]
    elif file_type == "md":
        # 处理 Markdown 文件
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
        return [content]  # 整个文件作为一个"页"
    else:
        raise ValueError(f"不支持的文件类型: {file_type}")


def split_by_structure(content: str, chunk_size: int = 800,
                       file_name: str = "") -> List[Tuple[str, str]]:
    """
    按结构切分，返回 [(chunk_text, header_path), ...]

    - Markdown：按标题层级切（边界稳定，过时判断靠它，见设计文档 §4.7）
    - 其他格式：退回固定长度切分（header_path 为空）
    """
    if file_name and is_markdown(file_name):
        return split_markdown_by_headers(content, max_chars=chunk_size)

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=100,
        separators=["\n\n", "\n", "。", "！", "？", " ", ""],
    )
    chunks = splitter.split_text(content)
    return [(chunk, "") for chunk in chunks]


def ingest_document(kb_id: str, file_path: str, file_name: str) -> str:
    """
    摄取一个文档：提取 → 切分 → 入库
    返回 document_id
    """
    db = SessionLocal()
    doc = None  # 避免在创建 doc 之前出错时，except 里引用未定义变量
    try:
        # 1. 创建文档记录
        file_type = Path(file_path).suffix[1:]  # 去掉 .
        doc_key = parse_doc_key(file_name)
        # 同一 kb 内同一 doc_key 已存在 → 视为新版本（旧版 chunk 的过时处理在 Day 29）
        latest = (
            db.query(func.max(Document.version))
            .filter(Document.kb_id == kb_id, Document.doc_key == doc_key)
            .scalar()
        )
        doc = Document(
            id=str(uuid.uuid4()),
            kb_id=kb_id,
            name=file_name,
            doc_key=doc_key,
            version=(latest or 0) + 1,
            file_type=file_type,
            status=DocumentStatus.PENDING.value,
        )
        db.add(doc)
        db.commit()

        # 2. 提取文本
        pages = extract_text_from_file(file_path, file_type)
        full_text = "\n\n".join(pages)

        # 3. 切分
        chunks_data = split_by_structure(full_text, file_name=file_name)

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