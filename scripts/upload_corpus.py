#!/usr/bin/env python3
"""
Day 5：批量上传入库文档到 RAG 系统
用途：验证文档摄取、向量索引、检索精度
"""

import sys
import uuid
from pathlib import Path

# 直跑脚本时（python scripts/xxx.py）sys.path[0] 是 scripts/，项目根不在里面
# 这里把项目根插到最前，保证 `import app.*` 可用
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.db.models import KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402
from app.ingest.loader import ingest_document  # noqa: E402


def upload_corpus(corpus_dir: str, kb_name: str = "Day5 实验") -> str:
    """
    批量上传语料库
    返回 kb_id
    """
    db = SessionLocal()

    try:
        # 1. 创建知识库
        kb = KnowledgeBase(
            id=str(uuid.uuid4()),
            name=kb_name,
            description="Day 5 实验语料库（11 份入库文档）"
        )
        db.add(kb)
        db.commit()
        print(f"[OK] Create KB: {kb.name} (ID: {kb.id})")

        # 2. 遍历语料目录
        corpus_path = Path(corpus_dir)
        ingest_dir = corpus_path / "ingest"

        if not ingest_dir.exists():
            print(f"✗ 目录不存在: {ingest_dir}")
            return None

        # 3. 上传所有文档
        doc_count = 0
        chunk_count = 0
        vector_store = VectorStore()

        for md_file in sorted(ingest_dir.glob("*.md")):
            try:
                print(f"\nProcess: {md_file.name}")

                # 摄取文档（提取 + 切分 + 入库）
                doc_id = ingest_document(kb.id, str(md_file), md_file.name)
                doc_count += 1

                # 读取 chunk 并添加到向量库
                from app.db.models import Chunk
                chunks = db.query(Chunk).filter(Chunk.document_id == doc_id).all()
                chunk_count += len(chunks)

                vector_store.add_chunks(kb.id, [
                    {
                        "id": c.id,
                        "content": c.content,
                        "metadata": {
                            "document_id": c.document_id,
                            "sequence": c.sequence,
                            "file_name": md_file.name
                        }
                    }
                    for c in chunks
                ])

                print(f"  [OK] Upload: {len(chunks)} chunks")

            except Exception as e:
                print(f"  [ERROR] Upload failed: {e}")

        print(f"\n{'='*60}")
        print("Upload completed!")
        print(f"  KB: {kb.name}")
        print(f"  Docs: {doc_count}")
        print(f"  Chunks: {chunk_count}")
        print(f"{'='*60}")

        return kb.id

    finally:
        db.close()


if __name__ == "__main__":
    kb_id = upload_corpus("D:/evokb/data/corpus")
    if kb_id:
        print("\n下一步: 测试检索")
        print(f"kb_id = {kb_id}")
