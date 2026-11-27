"""删除真实验收写入的文档（dev 库专用，默认 dry-run）。

Day 28 的真实验收往库里传了 4 份文档（heldout_01 ×2、heldout_05、FIN-2024-001 v2），
它们让 Day 29 的「上传 v2 → 旧 chunk 待复核」无法验证（v2 已在库里，再传只会变 v3
去和 v2 比，内容相同 → 0 处变化）。本脚本把它们删掉，恢复到「9 份 v1」基线。

删除顺序很重要：

1. 先删**文档集合里的向量**（按 chunk id）——
   **不能用 `rebuild_index()`**：它会 `drop_collections()` 把经验集合一起清掉，
   Day 26/27 回灌的 6 条经验就没了；
2. 再删 `chunks` 行；
3. 最后删 `documents` 行。

用法：

    uv run python scripts/cleanup_acceptance_docs.py            # 只打印将删什么（dry-run）
    uv run python scripts/cleanup_acceptance_docs.py --yes      # 真删
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.models import Chunk, Document, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import DOCUMENTS, get_vector_store  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

DEFAULT_KB = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"

# (名字前缀, 只删哪个版本；None = 所有版本)
TARGETS = [
    ("heldout_01_加班补偿办法", None),
    ("heldout_05_股权激励计划摘要", None),
    ("FIN-2024-001-费用报销管理制度v2", None),
]


def main() -> int:
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb-id", default=DEFAULT_KB)
    parser.add_argument("--yes", action="store_true", help="真删（默认只打印）")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == args.kb_id).first()
        if kb is None:
            print(f"知识库不存在：{args.kb_id}")
            return 2

        targets = []
        for prefix, version in TARGETS:
            query = db.query(Document).filter(
                Document.kb_id == args.kb_id,
                Document.name.like(f"{prefix}%"),
            )
            if version is not None:
                query = query.filter(Document.version == version)
            targets.extend(query.all())

        if not targets:
            print("没有需要清理的文档。")
            return 0

        print("将删除以下文档（连同 chunk 与文档集合向量）：")
        doc_ids = []
        chunk_ids = []
        for doc in targets:
            chunks = db.query(Chunk).filter(Chunk.document_id == doc.id).all()
            doc_ids.append(doc.id)
            chunk_ids.extend(c.id for c in chunks)
            print(f"  - {doc.name}  v{doc.version}  chunks={len(chunks)}")

        print(f"合计：{len(doc_ids)} 份文档、{len(chunk_ids)} 个 chunk")

        if not args.yes:
            print("\n这是 dry-run。确认无误后加 --yes 执行。")
            return 0

        store = get_vector_store()
        deleted_vectors = 0
        if chunk_ids:
            collection = store.get_or_create_collection(args.kb_id, DOCUMENTS)
            collection.delete(ids=chunk_ids)
            deleted_vectors = len(chunk_ids)

        db.query(Chunk).filter(Chunk.document_id.in_(doc_ids)).delete(
            synchronize_session=False
        )
        db.query(Document).filter(Document.id.in_(doc_ids)).delete(
            synchronize_session=False
        )
        db.commit()

        docs_left = db.query(Document).filter(Document.kb_id == args.kb_id).count()
        chunks_left = (
            db.query(Chunk)
            .join(Document, Chunk.document_id == Document.id)
            .filter(Document.kb_id == args.kb_id)
            .count()
        )
        versions = (
            db.query(Document.doc_key, Document.version)
            .filter(Document.kb_id == args.kb_id, Document.version > 1)
            .all()
        )

        print(
            f"\n已删除向量 {deleted_vectors} 条｜文档剩 {docs_left} 份"
            f"｜chunk 剩 {chunks_left} 个"
        )
        print(f"仍是多版本的文档：{versions}")
        check = store.consistency_check(args.kb_id, verbose=False)
        print(f"一致性检查：{check}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
