#!/usr/bin/env python3
"""Day 7：问答 + 引用溯源验收（10 可答 + 3 不可答）"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.rag.qa import RAGEngine  # noqa: E402

ANSWERABLE = [
    ("一线城市员工住宿标准是多少？", "HR-2024-001"),
    ("员工迟到 10 分钟会扣多少工资？", "HR-2024-003"),
    ("年假有几天？", "HR-2024-003"),
    ("怎么申请 IT 账号？", "IT-2024-001"),
    ("出差住宿费超标了怎么办？", "HR-2024-001"),
    ("报销单据要在多久内提交？", "FIN-2024-001"),
    ("采购金额超过多少需要总经理审批？", "FIN-2024-002"),
    ("密码多少天需要更换一次？", "IT-2024-001"),
    ("试用期是多久？", "HR-2024-006"),
    ("年终奖怎么算？", "HR-2024-005"),
]

UNANSWERABLE = [
    "公司年会在哪里举办？",
    "P3 等级的年薪范围是多少？",
    "员工持股计划怎么参与？",
]

def main(kb_id: str):
    engine = RAGEngine()
    ok_cite, ok_gap = 0, 0

    print("=" * 70)
    print("可答问题")
    print("=" * 70)
    for question, expect_doc in ANSWERABLE:
        res = engine.ask(kb_id, question)
        cites = res["citations"]
        docs = [c["doc_name"] for c in cites]
        hit = any(expect_doc in d for d in docs)
        passed = (not res["is_gap"]) and bool(cites) and hit
        ok_cite += 1 if passed else 0

        print(f"\n[{('PASS' if passed else 'FAIL')}] {question}")
        print(f"  answer: {res['answer'][:90]}")
        print(f"  conf={res['confidence']} gap={res['is_gap']} 引用文档={docs}")
        for c in cites:
            print(f"    [{c['ref']}] {c['doc_name']} | {c['header_path']} | sim={c['similarity']}")

    print("\n" + "=" * 70)
    print("不可答问题（应回答「我不知道」）")
    print("=" * 70)
    for question in UNANSWERABLE:
        res = engine.ask(kb_id, question)
        passed = res["is_gap"] or "我不知道" in res["answer"]
        ok_gap += 1 if passed else 0
        print(f"\n[{('PASS' if passed else 'FAIL')}] {question}")
        print(f"  answer: {res['answer'][:90]}")
        print(f"  conf={res['confidence']} gap={res['is_gap']}")

    print("\n" + "=" * 70)
    print(f"可答问题通过: {ok_cite}/{len(ANSWERABLE)}（要求 >= 8）")
    print(f"不可答问题通过: {ok_gap}/{len(UNANSWERABLE)}")
    print("=" * 70)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/check_qa.py <kb_id>")
        raise SystemExit(1)
    main(sys.argv[1])
