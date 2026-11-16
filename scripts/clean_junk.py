#!/usr/bin/env python3
"""清理 Day 5 反复上传留下的残渣——只删两类：

1. 没有任何 chunk 的「空壳」知识库
2. status = failed 的文档

不删任何有内容的 KB 和 ready 文档。加 --dry-run 只报告不动手。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.enums import DocumentStatus  # noqa: E402
from app.db.models import Chunk, Document, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402


def main(dry_run: bool = False) -> None:
    db = SessionLocal()
    vs = VectorStore()

    try:
        # --- 1. 找出空壳知识库（没有任何 chunk） ---
        empty_kbs = []
        for kb in db.query(KnowledgeBase).all():
            n = (
                db.query(Chunk)
                .join(Document, Chunk.document_id == Document.id)
                .filter(Document.kb_id == kb.id)
                .count()
            )
            if n == 0:
                empty_kbs.append(kb)

        print(f"[空壳知识库] {len(empty_kbs)} 个")
        for kb in empty_kbs:
            print(f"  - {kb.name} ({kb.id})")

        # --- 2. 找出 failed 文档 ---
        failed_docs = (
            db.query(Document)
            .filter(Document.status == DocumentStatus.FAILED.value)
            .all()
        )
        print(f"\n[failed 文档] {len(failed_docs)} 份")
        for d in failed_docs:
            print(f"  - {d.name} (kb={d.kb_id})")

        if dry_run:
            print("\n[dry-run] 未做任何修改")
            return

        # --- 执行删除 ---
        for kb in empty_kbs:
            vs.drop_collections(kb.id)
            db.delete(kb)
        for d in failed_docs:
            db.delete(d)
        db.commit()

        print(f"\n[完成] 删除 {len(empty_kbs)} 个空壳 KB、{len(failed_docs)} 份 failed 文档")

        remain = db.query(KnowledgeBase).all()
        print(f"[剩余] {len(remain)} 个知识库")
        for kb in remain:
            n = (
                db.query(Chunk)
                .join(Document, Chunk.document_id == Document.id)
                .filter(Document.kb_id == kb.id)
                .count()
            )
            print(f"  - {kb.name} ({kb.id}): {n} chunks")
    finally:
        db.close()


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
