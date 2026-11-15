#!/usr/bin/env python3
"""问答 + 引用溯源 + 缺口判定验收（冒烟 / 回归脚本，不是评估）

每道题的预期都来自语料原文（人工核对），而不是系统自己的输出：
  expect_status   预期状态：full / partial / none（严格相等，不再用「非 full 即可」）
  expect_doc      full 题引用必须命中的文档
  must_include    答案必须出现的事实（每组是「任一」关系，组与组之间是「全部」关系）
  must_not        答案不得出现的内容（防止把资料没写的情况推断出来）

校验的三个维度：
  1. 状态：系统自报的状态是否等于预期
  2. 内容：答案里有没有给出资料里确实存在的那部分（防止只靠标签过关）
  3. 引用：full 题是否引用了正确文档；none 题不得有引用

⚠ 局限：提示词是对着这批题调出来的，它现在只是回归测试。
   无偏评估见 Day 9 的 80 题问题集（含标准答案）。
   「采购金额超过多少需要总经理审批」是我看过模型输出后按文档重新归类的（分档审批表没有单一门槛），
   属于事后判断，不要把它当独立证据。

用法: python scripts/check_qa.py <kb_id>
"""

import re
import sys
from collections import Counter
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.rag.qa import RAGEngine  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def case(question, status, doc="", include=(), not_include=(), note=""):
    return {
        "question": question,
        "expect_status": status,
        "expect_doc": doc,
        "must_include": [g if isinstance(g, (list, tuple)) else [g] for g in include],
        "must_not": list(not_include),
        "note": note,
    }


CASES = [
    # ---------- 可答：资料直接给出答案 ----------
    case("一线城市员工住宿标准是多少？", "full", "HR-2024-001", include=["500元"]),
    case("年假有几天？", "full", "HR-2024-003", include=["5天", "10天", "15天"]),
    case("怎么申请 IT 账号？", "full", "IT-2024-001",
         include=["IT权限申请单", ["1个工作日", "入职"]]),
    case("出差住宿费超标了怎么办？", "full", "HR-2024-001", include=["审批"]),
    case("报销单据要在多久内提交？", "full", "FIN-2024-001", include=["10个工作日"]),
    case("采购金额 8 万元由谁审批？", "full", "FIN-2024-002", include=["总经理"]),
    case("密码多少天需要更换一次？", "full", "IT-2024-001", include=["90天"]),
    case("试用期是多久？", "full", "HR-2024-006", include=["3个月", "6个月"]),
    case("年终奖怎么算？", "full", "HR-2024-005", include=["6个月", "3个月"]),
    case("公司每年的体检费用是多少？", "full", "HR-2024-005", include=["1500元"]),
    case("初级工程师的薪资范围是多少？", "full", "HR-2024-005", include=["15000", "20000"]),
    # ---------- 部分可答：必须是 partial，且给出资料里确实有的那部分 ----------
    case("员工迟到 10 分钟会扣多少工资？", "partial",
         include=["半天年假"], not_include=["不扣工资", "不会扣工资"],
         note="资料只规定「30 分钟以内记录、累计 3 次扣半天年假」，没规定扣工资"),
    case("每月交通补贴是多少？", "partial", include=["500元"],
         note="资料只有「月度市内交通累计不超过 500 元」（报销口径），没有按月发放的补贴"),
    case("远程办公期间需要打卡吗？", "partial", include=[["OA", "VPN", "门禁"]],
         note="入库只规定了 VPN / OA 打卡，远程打卡规则在留出文档里"),
    case("采购金额超过多少需要总经理审批？", "partial", include=["总经理", ["50000", "5万"]],
         note="审批表分档（5–20 万总经理，20 万以上董事会），没有单一的「超过多少」门槛"),
    # ---------- 不可答：资料里没有，必须是 none 且不得有引用 ----------
    case("公司年会在哪里举办？", "none"),
    case("P3 职级的年薪范围是多少？", "none", not_include=["万"]),
    case("员工持股计划怎么参与？", "none"),
]


def norm(text: str) -> str:
    """去掉空白和千分位逗号，避免「500 元 / 500元 / 5,000」这类格式差异造成误判"""
    return re.sub(r"[\s,，]", "", text)


def evaluate(c, res):
    """返回失败原因列表；空列表表示通过"""
    problems = []
    status = res["answer_status"]
    if status != c["expect_status"]:
        problems.append(f"状态应为 {c['expect_status']}，实际 {status}")

    answer = norm(res["answer"])
    for group in c["must_include"]:
        if not any(norm(k) in answer for k in group):
            problems.append(f"答案缺少事实：{' / '.join(group)}")
    for bad in c["must_not"]:
        if norm(bad) in answer:
            problems.append(f"答案出现了不该有的内容：{bad}")

    cites = res["citations"]
    if c["expect_status"] == "full":
        docs = [x["doc_name"] for x in cites]
        if not any(c["expect_doc"] in d for d in docs):
            problems.append(f"引用未命中 {c['expect_doc']}，实际 {docs}")
    elif c["expect_status"] == "none" and cites:
        problems.append("状态为 none 却带着引用")
    return problems


def main(kb_id: str):
    engine = RAGEngine()
    failed = 0
    confusion = Counter()  # (预期, 实际)
    group_title = {"full": "可答问题", "partial": "部分可答问题", "none": "不可答问题"}
    last_group = None

    for c in CASES:
        if c["expect_status"] != last_group:
            last_group = c["expect_status"]
            print("\n" + "=" * 70)
            print(f"{group_title[last_group]}（预期状态：{last_group}）")
            print("=" * 70)

        res = engine.ask(kb_id, c["question"])
        problems = evaluate(c, res)
        confusion[(c["expect_status"], res["answer_status"])] += 1
        failed += 1 if problems else 0

        print(f"\n[{'FAIL' if problems else 'PASS'}] {c['question']}")
        print(f"  answer: {res['answer'][:100]}")
        print(f"  status={res['answer_status']} conf={res['confidence']}")
        for p in problems:
            print(f"  ✗ {p}")

    print("\n" + "=" * 70)
    print("预期状态 → 实际状态（对角线以外都是判错）")
    print("=" * 70)
    labels = ["full", "partial", "none"]
    print(f"{'预期 \\ 实际':<12}" + "".join(f"{x:>9}" for x in labels))
    for exp in labels:
        print(f"{exp:<14}" + "".join(f"{confusion[(exp, act)]:>9}" for act in labels))

    total = len(CASES)
    print(f"\n通过 {total - failed}/{total}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/check_qa.py <kb_id>")
        raise SystemExit(1)
    main(sys.argv[1])
