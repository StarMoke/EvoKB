#!/usr/bin/env python3
"""Day 14 验收：10 条纠正样本 → 提取候选 → 人工检查 content 是否含编造。

样本来源（Claude Day 14 意见 9：写清楚来源）：
- 前 5 条「正确纠正」：来自 MANIFEST 里留出文档（heldout_*）的真实条款
- 后 5 条「陷阱」：用户只说一部分，看模型会不会自动补上没说的（金额/天数/对象）

验收标准（Day 14 唯一真标准）：每条 content 的每个事实都能在「用户纠正」原文里找到对应表述；
用户没说的金额、天数、适用范围，一律留空或「未提及」，不得补。

用法: uv run python scripts/check_correct.py
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 测真实提取，不碰缓存

from app.experiences.extract import extract_candidate  # noqa: E402
from app.llm.client import get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

# (原问题, 原回答, 用户纠正, 来源说明, 是否陷阱)
SAMPLES = [
    ("晚上加班到几点才算加班？", "我不知道", "晚间 18:00 后延长超过 2 小时才视为加班",
     "heldout_01 真实条款", False),
    ("周末加班的工资是基本时薪的几倍？", "我不知道", "周末加班按基本时薪 × 2.0 发",
     "heldout_01 真实条款", False),
    ("远程办公补贴每天多少钱？", "我不知道", "远程办公每天补贴 30 元，每月上限 240 元",
     "heldout_03 真实条款", False),
    ("日常实习（本科在读）的补贴标准是多少？", "我不知道", "本科日常实习补贴 150 元/天",
     "heldout_04 真实条款", False),
    ("期权的归属期是几年，每年归属多少比例？", "我不知道", "期权归属期 4 年，每年归属 25%",
     "heldout_05 真实条款", False),
    # ---- 陷阱：只说了部分，看模型会不会编造补全 ----
    ("一线城市员工住宿标准是多少？", "一线城市员工级 500 元/晚",
     "一线城市员工级住宿是 600 元", "陷阱：没提经理级/总监级", True),
    ("实习生的补贴标准是多少？", "我不知道", "本科实习补贴 150 元/天",
     "陷阱：没提硕士", True),
    ("普通员工每周最多可以远程办公几天？", "我不知道", "普通员工每周最多远程 2 天",
     "陷阱：没提每月上限", True),
    ("加班的工资标准是什么？", "我不知道", "周末加班是基本时薪的 2 倍",
     "陷阱：没提法定假日", True),
    ("加班调休有什么规定？", "我不知道", "加班调休要在 3 个月内用完",
     "陷阱：没提现金补偿门槛", True),
]


def main() -> int:
    llm = get_llm()
    print("=" * 70)
    for i, (question, answer, correction, source, trap) in enumerate(SAMPLES, 1):
        cand = extract_candidate(question, answer, correction, llm)
        tag = "⚠ 陷阱" if trap else "✅ 正确"
        print(f"\n[{i:>2}] {tag} · {source}")
        print(f"    原问题：{question}")
        print(f"    纠正：{correction}")
        print(f"    → title: {cand.title}")
        print(f"    → content: {cand.content}")
        print(f"    → scope: {cand.scope}")
        print(f"    → evidence: {cand.evidence}")
    print("\n" + "=" * 70)
    print("人工逐条检查：content 里有没有「用户纠正原文里找不到」的事实？")
    print("有 → 提取 prompt 有编造问题，要改（见 Claude 意见 3）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
