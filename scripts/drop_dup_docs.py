#!/usr/bin/env python3
"""删除已归档的重复文档（01-06 那套）及其 chunk

这 6 份文档已移到 data/corpus/_archive_dup/，与 HR/FIN/IT-2024-xxx 那套内容重叠，
留在索引里会稀释检索排名（Day 5 devlog 已标记）。

只删这 6 个指定文件名，不碰其他任何文档。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Chunk, Document, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402

DUP_NAMES = [
    "01_差旅管理制度.md",
    "02_费用报销管理办法.md",
    "03_请假与考勤管理规则.md",
    "04_IT系统与账号管理手册.md",
    "05_采购与供应商管理规定.md",
    "06_信息安全与保密管理规程.md",
]


def main(dry_run: bool = False) -> None:
    db = SessionLocal()
    vs = VectorStore()

    try:
        docs = db.query(Document).filter(Document.name.in_(DUP_NAMES)).all()
        if not docs:
            print("没有找到需要删除的重复文档")
            return

        kb_ids = {d.kb_id for d in docs}
        print(f"[找到] {len(docs)} 份重复文档")
        for d in docs:
            n = db.query(Chunk).filter(Chunk.document_id == d.id).count()
            print(f"  - {d.name}: {n} chunks")

        if dry_run:
            print("\n[dry-run] 未做任何修改")
            return

        for d in docs:
            db.delete(d)  # chunk 由 cascade 删除
        db.commit()

        print(f"\n[完成] 删除 {len(docs)} 份文档及其 chunk")

        # 重建受影响的 KB，让向量库跟上
        for kb_id in kb_ids:
            kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
            print(f"\n[重建] {kb.name} ({kb_id})")
            vs.rebuild_index(kb_id)
            vs.consistency_check(kb_id)
    finally:
        db.close()


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
