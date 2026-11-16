#!/usr/bin/env python3
"""Day 5：检索精度验证

对一批已知答案的问题跑检索，检查：
1. top_k 是否命中正确的文档
2. header_path 是否指向合理小节
3. 缺口类问题（只在留出文档里）的相似度是否明显更低
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Chunk  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402

# (问题, 期望命中的文档名关键词, 是否为缺口)
# 命中判定看「文档名」，不看 chunk 正文：正文措辞千变万化，文档名才是稳定的归属信号。
TEST_CASES = [
    ("一线城市经济舱机票标准是多少？", "HR-2024-001", False),
    ("员工迟到 10 分钟会扣多少工资？", "HR-2024-003", False),
    ("年假有几天？", "HR-2024-003", False),
    ("怎么申请 IT 账号？", "IT-2024-001", False),
    ("出差住宿费超标了怎么处理？", "HR-2024-001", False),
    # 加班/调休规则库里确实有（HR-2024-003 第四章），属于可答题，不是缺口
    ("加班超过几个小时才能申请调休？", "HR-2024-003", False),
    # 缺口类：内容只在 heldout 里，库里没有
    ("P3 等级的年薪范围是多少？", "HR-2024-005", True),
]


def main(kb_id: str, top_k: int = 5):
    store = VectorStore()
    db = SessionLocal()

    try:
        hit, total = 0, 0
        gap_max_sims = []
        normal_max_sims = []

        for question, expect, is_gap in TEST_CASES:
            results = store.search(kb_id, question, top_k=top_k)
            print(f"\n{'=' * 66}")
            print(f"[{'缺口' if is_gap else '正常'}] {question}")

            if not results:
                print("  (无检索结果)")
                continue

            max_sim = 1 - min(r["distance"] for r in results)
            (gap_max_sims if is_gap else normal_max_sims).append(max_sim)

            top3 = []
            for i, r in enumerate(results[:3], 1):
                chunk = db.query(Chunk).filter(Chunk.id == r["id"]).first()
                header = chunk.header_path if chunk else ""
                doc_name = chunk.document.name if chunk and chunk.document else ""
                top3.append(doc_name)
                sim = 1 - r["distance"]
                print(f"  {i}. sim={sim:.3f} | {doc_name} | {header}")
                print(f"     {r['content'][:60].replace(chr(10), ' ')}...")

            if not is_gap:
                total += 1
                if any(expect in name for name in top3):
                    hit += 1
                    print(f"  [OK] top3 命中预期文档: {expect}")
                else:
                    print(f"  [MISS] top3 未命中预期文档: {expect}")

        print(f"\n{'=' * 66}")
        print("检索精度汇总")
        print(f"  正常问题命中率: {hit}/{total}")
        if normal_max_sims:
            print(f"  正常问题最高相似度均值: {sum(normal_max_sims) / len(normal_max_sims):.3f}")
        if gap_max_sims:
            print(f"  缺口问题最高相似度均值: {sum(gap_max_sims) / len(gap_max_sims):.3f}")
        if normal_max_sims and gap_max_sims:
            normal_avg = sum(normal_max_sims) / len(normal_max_sims)
            gap_avg = sum(gap_max_sims) / len(gap_max_sims)
            print(f"  区分度（正常 - 缺口）: {normal_avg - gap_avg:.3f}")
    finally:
        db.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/check_retrieval.py <kb_id>")
        raise SystemExit(1)
    main(sys.argv[1])
