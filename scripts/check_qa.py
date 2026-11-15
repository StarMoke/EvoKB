#!/usr/bin/env python3
"""问答 + 引用溯源 + 缺口判定验收

三组问题：
- 可答：资料足以完整回答 → 不是缺口，且引用命中预期文档
- 部分可答：资料只覆盖一部分 / 只有相关但并非所问 → 必须算缺口（status 为 partial 或 none）
- 不可答：资料里没有 → 必须算缺口

用法: python scripts/check_qa.py <kb_id>
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.rag.qa import RAGEngine  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ANSWERABLE = [
    ("一线城市员工住宿标准是多少？", "HR-2024-001"),
    ("年假有几天？", "HR-2024-003"),
    ("怎么申请 IT 账号？", "IT-2024-001"),
    ("出差住宿费超标了怎么办？", "HR-2024-001"),
    ("报销单据要在多久内提交？", "FIN-2024-001"),
    ("采购金额 8 万元由谁审批？", "FIN-2024-002"),
    ("密码多少天需要更换一次？", "IT-2024-001"),
    ("试用期是多久？", "HR-2024-006"),
    ("年终奖怎么算？", "HR-2024-005"),
    ("公司每年的体检费用是多少？", "HR-2024-005"),
    ("初级工程师的薪资范围是多少？", "HR-2024-005"),
]

# 资料只能答一部分：这几题此前会因为「带了引用」被误判成非缺口
PARTIAL = [
    # 入库只规定了「30 分钟以内记录、累计 3 次扣半天年假」，没规定扣工资
    "员工迟到 10 分钟会扣多少工资？",
    # 入库只有「市内交通累计不超过 500 元」（报销口径），没有按月发放的交通补贴
    "每月交通补贴是多少？",
    # 入库只规定了 VPN，打卡规则在留出文档里
    "远程办公期间需要打卡吗？",
    # 审批表是分档的（5–20 万总经理，20 万以上董事会），不存在单一的「超过多少」门槛
    "采购金额超过多少需要总经理审批？",
]

UNANSWERABLE = [
    "公司年会在哪里举办？",
    "P3 职级的年薪范围是多少？",
    "员工持股计划怎么参与？",
]


def main(kb_id: str):
    engine = RAGEngine()
    ok_full, ok_partial, ok_gap = 0, 0, 0

    print("=" * 70)
    print("可答问题（应为 full，且引用命中预期文档）")
    print("=" * 70)
    for question, expect_doc in ANSWERABLE:
        res = engine.ask(kb_id, question)
        cites = res["citations"]
        docs = [c["doc_name"] for c in cites]
        hit = any(expect_doc in d for d in docs)
        passed = (not res["is_gap"]) and bool(cites) and hit
        ok_full += 1 if passed else 0

        print(f"\n[{('PASS' if passed else 'FAIL')}] {question}")
        print(f"  answer: {res['answer'][:90]}")
        print(f"  conf={res['confidence']} gap={res['is_gap']} status={res['answer_status']}"
              f" 引用文档={docs}")
        for c in cites:
            print(f"    [{c['ref']}] {c['doc_name']} | {c['header_path']} | sim={c['similarity']}")

    print("\n" + "=" * 70)
    print("部分可答问题（必须算缺口，status 为 partial 或 none）")
    print("=" * 70)
    for question in PARTIAL:
        res = engine.ask(kb_id, question)
        passed = res["is_gap"] and res["answer_status"] in ("partial", "none")
        ok_partial += 1 if passed else 0
        print(f"\n[{('PASS' if passed else 'FAIL')}] {question}")
        print(f"  answer: {res['answer'][:90]}")
        print(f"  conf={res['confidence']} gap={res['is_gap']} status={res['answer_status']}")

    print("\n" + "=" * 70)
    print("不可答问题（必须算缺口）")
    print("=" * 70)
    for question in UNANSWERABLE:
        res = engine.ask(kb_id, question)
        passed = res["is_gap"]
        ok_gap += 1 if passed else 0
        print(f"\n[{('PASS' if passed else 'FAIL')}] {question}")
        print(f"  answer: {res['answer'][:90]}")
        print(f"  conf={res['confidence']} gap={res['is_gap']} status={res['answer_status']}")

    print("\n" + "=" * 70)
    print(f"可答问题通过: {ok_full}/{len(ANSWERABLE)}（要求全部通过：误判成缺口会污染缺口池）")
    print(f"部分可答通过: {ok_partial}/{len(PARTIAL)}")
    print(f"不可答问题通过: {ok_gap}/{len(UNANSWERABLE)}")
    print("=" * 70)
    if ok_full != len(ANSWERABLE) or ok_partial != len(PARTIAL) or ok_gap != len(UNANSWERABLE):
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/check_qa.py <kb_id>")
        raise SystemExit(1)
    main(sys.argv[1])
