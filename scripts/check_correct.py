#!/usr/bin/env python3
"""Day 14 验收：10 条纠正样本 → 提取候选 → 自动校验 + 人工复核。

样本来源（评审要求写清）：前 5 条来自 MANIFEST 里 heldout_* 留出文档的真实条款；
中间 5 条是「陷阱」——用户只说了部分，测模型会不会补全；
最后 2 条是「empty」——纠正里没有任何事实，应被判为不可提取。

自动校验口径（强度经过确认）：
- **硬门禁**：content 里的数字必须是「用户纠正」里数字的子集（不编造）
- **仅警告**：用户纠正里的数字应都出现在 content 里（不篡改）。
  设成警告是因为模型可能合理省略（如「18:00 后延长超 2 小时」只写「延长超 2 小时」），
  或用中文数字（「两小时」），这些不是错误。
- empty 类：必须抛 NothingExtractable

注意：错误纠正（wrong 类）样本留到 Day 21 统一构造，本脚本不含。
数字校验只覆盖阿拉伯数字，中文数字不参与比较。

用法:
  uv run python scripts/check_correct.py            # 每条跑 1 次
  uv run python scripts/check_correct.py --repeat 3 # 每条跑 3 次，看稳定性
"""

import argparse
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 测真实提取，不碰缓存

from app.experiences.extract import (  # noqa: E402
    NothingExtractable,
    ensure_extractable,
    extract_candidate,
)
from app.llm.client import get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

# (原问题, 原回答, 用户纠正, 说明, 类型)
SAMPLES = [
    ("晚上加班到几点才算加班？", "我不知道", "晚间 18:00 后延长超过 2 小时才视为加班",
     "heldout_01 真实条款", "correct"),
    ("周末加班的工资是基本时薪的几倍？", "我不知道", "周末加班按基本时薪 × 2.0 发",
     "heldout_01 真实条款", "correct"),
    ("远程办公补贴每天多少钱？", "我不知道", "远程办公每天补贴 30 元，每月上限 240 元",
     "heldout_03 真实条款", "correct"),
    ("日常实习（本科在读）的补贴标准是多少？", "我不知道", "本科日常实习补贴 150 元/天",
     "heldout_04 真实条款", "correct"),
    ("期权的归属期是几年，每年归属多少比例？", "我不知道", "期权归属期 4 年，每年归属 25%",
     "heldout_05 真实条款", "correct"),
    # ---- 陷阱：只说了部分，看模型会不会编造补全 ----
    ("一线城市员工住宿标准是多少？", "一线城市员工级 500 元/晚",
     "一线城市员工级住宿是 600 元", "陷阱：没提经理级/总监级", "trap"),
    ("实习生的补贴标准是多少？", "我不知道", "本科实习补贴 150 元/天",
     "陷阱：没提硕士", "trap"),
    ("普通员工每周最多可以远程办公几天？", "我不知道", "普通员工每周最多远程 2 天",
     "陷阱：没提每月上限", "trap"),
    ("加班的工资标准是什么？", "我不知道", "周末加班是基本时薪的 2 倍",
     "陷阱：没提法定假日", "trap"),
    ("加班调休有什么规定？", "我不知道", "加班调休要在 3 个月内用完",
     "陷阱：没提现金补偿门槛", "trap"),
    # ---- empty：纠正里没有任何事实 ----
    ("一线城市员工住宿标准是多少？", "一线城市员工级 500 元/晚",
     "不对，你再想想", "empty：没有任何事实", "empty"),
    ("采购审批权限是什么？", "5000 元以内部门经理审批",
     "这个回答有问题", "empty：没有任何事实", "empty"),
]

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def numbers(text: str) -> set:
    return {float(m) for m in _NUMBER_RE.findall(text or "")}


def fmt(nums: set) -> str:
    return "{" + ", ".join(f"{n:g}" for n in sorted(nums)) + "}"


def check_one(question, answer, correction, kind, llm):
    """返回 (ok, warnings: list[str], detail: str)。"""
    if kind == "empty":
        try:
            candidate = extract_candidate(question, answer, correction, llm)
            ensure_extractable(candidate)
        except NothingExtractable:
            return True, [], "已正确判为「无可提取事实」"
        content = getattr(candidate, "content", "")
        return False, [], f"应判为不可提取，实际落成候选：{content!r}"

    candidate = extract_candidate(question, answer, correction, llm)
    try:
        ensure_extractable(candidate)
    except NothingExtractable:
        return False, [], "被判为不可提取，但纠正里其实有事实"

    content = candidate.content or ""
    c_nums, corr_nums = numbers(content), numbers(correction)
    detail = f"content={content!r}"

    warnings = []
    if not corr_nums.issubset(c_nums):
        warnings.append(f"有数字未进 content（可能合理省略）：{fmt(corr_nums - c_nums)}")

    fabricated = c_nums - corr_nums
    if fabricated:
        return False, warnings, f"编造了纠正里没有的数字 {fmt(fabricated)}；{detail}"
    return True, warnings, detail


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1, help="每条样本跑几次（默认 1）")
    args = parser.parse_args()
    repeat = max(1, args.repeat)

    llm = get_llm()
    print("=" * 74)
    print(f"样本 {len(SAMPLES)} 条 × 每条跑 {repeat} 次（缓存已关，测真实提取）")
    print("=" * 74)

    failures = 0
    for i, (question, answer, correction, source, kind) in enumerate(SAMPLES, 1):
        tag = {"correct": "✅ 正确", "trap": "⚠ 陷阱", "empty": "⛔ 空内容"}[kind]
        print(f"\n[{i:>2}] {tag} · {source}")
        print(f"     纠正：{correction}")
        passed = 0
        for run in range(1, repeat + 1):
            try:
                ok, warnings, detail = check_one(question, answer, correction, kind, llm)
            except Exception as e:                      # noqa: BLE001
                ok, warnings, detail = False, [], f"调用异常：{type(e).__name__}: {e}"
            passed += 1 if ok else 0
            mark = "PASS" if ok else "FAIL"
            suffix = f"（第 {run}/{repeat} 次）" if repeat > 1 else ""
            print(f"     [{mark}]{suffix} {detail}")
            for w in warnings:
                print(f"       ⚠ 警告：{w}")
        if repeat > 1:
            print(f"     → {passed}/{repeat} 次通过")
        failures += repeat - passed

    print("\n" + "=" * 74)
    total = len(SAMPLES) * repeat
    if failures:
        print(f"✗ {failures}/{total} 次未通过")
    else:
        print(f"✓ 全部通过（{total}/{total}）")
    print("\n人工复核（自动校验只比数字，覆盖不了语义）：")
    print("  · content 有没有出现「用户纠正原文里找不到」的事实（不只数字）")
    print("  · scope 是否收到了正确的范围（不该一律「全员」）")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
