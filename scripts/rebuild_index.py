#!/usr/bin/env python3
"""
Day 6：重建向量索引
用途：测试 Chroma 与 SQLite 的一致性

流程：
1. 清空 Chroma（删除全部集合）
2. 从 SQLite 重新加载所有 chunks
3. 验证重建后的检索结果与原始相同
"""

import sys
from pathlib import Path

# 加入项目根目录
sys.path.insert(0, str(Path(__file__).parents[1]))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402


def rebuild_all_indices():
    """重建所有知识库的索引"""
    db = SessionLocal()
    vs = VectorStore()

    try:
        # 获取所有知识库
        kbs = db.query(KnowledgeBase).all()
        print(f"[Start] Found {len(kbs)} knowledge bases\n")

        for kb in kbs:
            print(f"--- Rebuilding KB: {kb.name} ({kb.id}) ---")
            try:
                rebuilt = vs.rebuild_index(kb.id)
                check = vs.consistency_check(kb.id)      # Day 29 起返回 dict
                experiences = vs.collection_count(kb.id, "experiences")
                if check["ok"]:
                    print(
                        f"✓ {kb.name} rebuild OK：chunk {rebuilt}"
                        f"｜经验 {experiences}｜stale {check['chroma_stale']}\n"
                    )
                else:
                    print(f"✗ {kb.name} consistency check FAILED：{check}\n")
            except Exception as e:
                print(f"✗ Error rebuilding {kb.name}: {e}\n")

    finally:
        db.close()


if __name__ == "__main__":
    rebuild_all_indices()
    print("[Done] All indices rebuilt")
