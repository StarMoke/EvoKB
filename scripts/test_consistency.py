#!/usr/bin/env python3
"""Day 6 核心验收：删掉 Chroma → 从 SQLite 重建 → 检索结果不变

验证「SQLite 是唯一事实源，向量库只是可重建的派生索引」。
不真的删目录（避免误删），用 drop_collections 达到同样效果。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402

QUERIES = [
    "出差住宿费超标了怎么办？",
    "怎么申请 IT 账号？",
    "一线城市员工住宿标准是多少？",
    "年假有几天？",
    "采购金额超过多少需要总经理审批？",
]


def pick_kb(db):
    """挑 chunk 数最多的那个知识库"""
    best, best_n = None, 0
    for kb in db.query(KnowledgeBase).all():
        n = VectorStore().collection_count(kb.id)
        if n > best_n:
            best, best_n = kb, n
    return best


def snapshot(vs, kb_id):
    """跑一遍查询，记录命中的 chunk id 顺序与相似度

    id 顺序 = 重建前后必须一致的判据；
    相似度单独返回，用于观察距离度量是否变化（L2 → cosine 会改变绝对数值）。
    """
    ids, sims = {}, {}
    for q in QUERIES:
        hits = vs.search(kb_id, q, top_k=3)
        ids[q] = [h["id"] for h in hits]
        sims[q] = [round(h["similarity"], 4) for h in hits]
    return ids, sims


def main():
    db = SessionLocal()
    kb = pick_kb(db)
    db.close()

    if not kb:
        print("✗ 没有可用知识库，先跑 upload_corpus.py")
        return 1

    vs = VectorStore()
    print(f"[KB] {kb.name} ({kb.id})")

    # 1. 记录重建前状态
    before_count = vs.collection_count(kb.id)
    print(f"\n[Step 1] 重建前：SQLite/Chroma = {before_count} 条")
    before_ids, before_sims = snapshot(vs, kb.id)
    for q, ids in before_ids.items():
        preview = f"{ids[0][:8]}… sim={before_sims[q][0]:.4f}" if ids else "无命中"
        print(f"  {q} → {preview}")

    # 2. 丢弃向量集合（等价于删掉 Chroma 目录）
    print("\n[Step 2] 丢弃 Chroma 集合…")
    vs.drop_collections(kb.id)
    print(f"  丢弃后 Chroma 条数：{vs.collection_count(kb.id)}")

    # 3. 从 SQLite 重建
    print("\n[Step 3] 从 SQLite 重建…")
    n = vs.rebuild_index(kb.id)
    print(f"  重建 {n} 条")

    # 4. 一致性检查
    print("\n[Step 4] 一致性检查")
    check = vs.consistency_check(kb.id)

    # 5. 对比检索结果
    print("\n[Step 5] 重建后检索")
    after_ids, after_sims = snapshot(vs, kb.id)
    for q, ids in after_ids.items():
        preview = f"{ids[0][:8]}… sim={after_sims[q][0]:.4f}" if ids else "无命中"
        print(f"  {q} → {preview}")

    # 6. 判定：chunk id 与排序必须一致；相似度变化单独说明
    print("\n" + "=" * 64)
    same = before_ids == after_ids
    if same and check["ok"]:
        print("✓ PASS：重建后检索结果与重建前完全一致")
        print(f"          {len(QUERIES)} 个查询的 top-3 chunk id 与排序全部相同")
        changed = [q for q in QUERIES if before_sims[q] != after_sims[q]]
        if changed:
            print(f"          注意：{len(changed)} 个查询的相似度绝对值变了")
            print("          （重建前是 L2 距离换算，重建后是 cosine，排序未受影响）")
        rc = 0
    else:
        print("✗ FAIL")
        if not check["ok"]:
            print(f"          一致性检查未通过：{check}")
        for q in QUERIES:
            if before_ids[q] != after_ids[q]:
                print(f"          差异查询：{q}")
                print(f"            重建前 {before_ids[q]}")
                print(f"            重建后 {after_ids[q]}")
        rc = 1
    print("=" * 64)
    return rc


if __name__ == "__main__":
    sys.exit(main())
