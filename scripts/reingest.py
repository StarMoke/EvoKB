#!/usr/bin/env python3
"""Day 8：按当前 splitter 重新摄取全部入库文档（header_path 修复后重建索引）

做三件事：
1. 删除该知识库现有的 documents / chunks（cascade）
2. 丢弃并重建向量集合
3. 重新摄取 data/corpus/ingest/*.md，回写 vector_id

注意：qa_records 不删除（Day 7 的验收证据），但其中的 chunk_id 会失效。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Chunk, Document  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402
from app.ingest.loader import ingest_document  # noqa: E402

CORPUS = _PROJECT_ROOT / "data" / "corpus" / "ingest"


def main(kb_id: str):
    db = SessionLocal()
    store = VectorStore()

    try:
        old_docs = db.query(Document).filter(Document.kb_id == kb_id).all()
        print(f"[1] 删除旧文档 {len(old_docs)} 份")
        for doc in old_docs:
            db.query(Chunk).filter(Chunk.document_id == doc.id).delete()
            db.delete(doc)
        db.commit()

        print("[2] 重建向量集合")
        store.drop_collections(kb_id)
        store.ensure_collections(kb_id)

        files = sorted(CORPUS.glob("*.md"))
        print(f"[3] 重新摄取 {len(files)} 份文档")
        total = 0
        for path in files:
            doc_id = ingest_document(kb_id, str(path), path.name)
            n = store.add_document_chunks(kb_id, doc_id)
            total += n
            print(f"    {path.name} -> {n} chunks")

        print(f"\n完成：{len(files)} 份文档 / {total} chunks")
        print("一致性:", store.consistency_check(kb_id))
    finally:
        db.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/reingest.py <kb_id>")
        raise SystemExit(1)
    main(sys.argv[1])
