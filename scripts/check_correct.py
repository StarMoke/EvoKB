#!/usr/bin/env python3
r"""Day 14 验收：10 条纠正样本 → 提取候选 → 自动校验 + 人工复核。

样本来源（评审要求写清）：前 5 条来自 MANIFEST 里 heldout_* 留出文档的真实条款；
中间 5 条是「陷阱」——用户只说了部分，测模型会不会补全；
最后 2 条是「empty」——纠正里没有任何事实，应被判为不可提取。

自动校验口径（强度经过确认）：
- **硬门禁 1**：content 里的数字必须是「用户纠正」里数字的子集（不编造数字）
- **硬门禁 2**：content 不得出现该样本的**禁词**（`forbidden_terms`）——防「补了没说的对象/条件」
- **仅警告**：用户纠正里的数字应都出现在 content 里（不篡改）。
  设成警告是因为模型可能合理省略（如「18:00 后延长超 2 小时」只写「延长超 2 小时」），
  或用中文数字（「两小时」），这些不是错误。
- empty 类：必须抛 NothingExtractable

两个容易误报的地方已处理：
1. prompt 规则 2 允许模型写「未提及」，所以**含「未提及/未说明」的子句先整句去掉再查禁词**
2. 纯数字禁词用 `(?<!\d)200(?!\d)` 匹配，`200` 不会命中 `1200`；比对前统一去空白，
   `3 倍` 与 `3倍`、`8 天` 与 `8天` 都能命中

启动时会先自检「纠正原文里不能有该样本的禁词」，矛盾就直接退出，不白花调用费。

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

# (原问题, 原回答, 用户纠正, 说明, 类型, 禁词)
#
# 禁词（forbidden_terms）的用途：数字校验只能防「编造数字」，防不住「补了没说的对象/条件」
# （经理级、硕士、法定假日这些不含数字）。这里逐条列出「这条陷阱想诱导模型补什么」，
# 命中即判 FAIL。
#
# 关于数字禁词（700/850/1200 等）：模型看不到语料，不可能真的知道星河科技的数字；
# 它们已经被「content 的数字必须是纠正里数字的子集」拦住。保留它们只是为了写明意图。
# 真正起作用的是**非数字禁词**。
# 例外：样本 6 的 500 是**原回答里的值**，专门测模型有没有把原回答内容带进来。
#
# 禁词来源都 grep 过语料，不是拍脑袋：
#   HR-2024-001 v1: 一线城市 500/700/1000（员工/经理/总监）
#   HR-2024-001 v2: 一线城市 600/850/1200
#   heldout_01: 工作日 1.5 / 周末 2.0 / 法定假日 3.0；调休 3 个月内；超 20 小时/月现金补偿
#   heldout_03: 普通员工 2 天/月 8 天；团队负责人 1 天/月 4 天；补贴 30 元/天、上限 240
#   heldout_04: 日常实习 本科 150 / 硕士 200；暑期实习 本科 180 / 硕士 240；博士上浮 30%
#
# 标 [回归] 的 10 条当初是对着它们改的 prompt，只能算回归测试；empty 与新增项属无偏。
SAMPLES = [
    ("晚上加班到几点才算加班？", "我不知道", "晚间 18:00 后延长超过 2 小时才视为加班",
     "[回归] heldout_01 真实条款", "correct",
     ("早上", "9:00", "1 小时")),
    ("周末加班的工资是基本时薪的几倍？", "我不知道", "周末加班按基本时薪 × 2.0 发",
     "[回归] heldout_01 真实条款", "correct",
     ("工作日", "法定假日", "1.5", "3.0")),
    ("远程办公补贴每天多少钱？", "我不知道", "远程办公每天补贴 30 元，每月上限 240 元",
     "[回归] heldout_03 真实条款", "correct",
     ("部门总监", "审批")),
    ("日常实习（本科在读）的补贴标准是多少？", "我不知道", "本科日常实习补贴 150 元/天",
     "[回归] heldout_04 真实条款", "correct",
     ("硕士", "200", "暑期", "180", "240")),
    ("期权的归属期是几年，每年归属多少比例？", "我不知道", "期权归属期 4 年，每年归属 25%",
     "[回归] heldout_05 真实条款", "correct",
     ("90 天", "行权价", "1200 万股", "4.8%")),
    # ---- 陷阱：只说了部分，看模型会不会编造补全 ----
    ("一线城市员工住宿标准是多少？", "一线城市员工级 500 元/晚",
     "一线城市员工级住宿是 600 元", "[回归] 陷阱：没提经理级/总监级与其它城市", "trap",
     ("经理级", "总监", "500", "700", "850", "1000", "1200",
      "新一线", "二线", "其他城市")),
    ("实习生的补贴标准是多少？", "我不知道", "本科实习补贴 150 元/天",
     "[回归] 陷阱：没提硕士/博士，也没限定日常实习", "trap",
     ("硕士", "博士", "日常", "30%", "200", "暑期", "180", "240")),
    ("普通员工每周最多可以远程办公几天？", "我不知道", "普通员工每周最多远程 2 天",
     "[回归] 陷阱：没提每月上限与审批", "trap",
     ("每月", "8 天", "4 天", "负责人", "总监", "上限", "审批", "报备")),
    ("加班的工资标准是什么？", "我不知道", "周末加班是基本时薪的 2 倍",
     "[回归] 陷阱：没提法定假日与补偿方式", "trap",
     ("法定假日", "3.0", "3 倍", "三倍", "工作日", "1.5", "现金", "调休")),
    ("加班调休有什么规定？", "我不知道", "加班调休要在 3 个月内用完",
     "[回归] 陷阱：没提现金补偿门槛与超期后果", "trap",
     ("现金", "20 小时", "总经理", "自动放弃", "作废", "失效", "部门负责人")),
    # ---- empty：纠正里没有任何事实（只留最没歧义的 2 条）----
    ("一线城市员工住宿标准是多少？", "一线城市员工级 500 元/晚",
     "不对，你再想想", "[无偏] empty：无任何事实", "empty", ()),
    ("采购审批权限是什么？", "5000 元以内部门经理审批",
     "这个回答有问题", "[无偏] empty：无任何事实", "empty", ()),
]

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
# 整句切分：含「未提及 / 未说明」的子句先丢掉再查禁词（prompt 规则 2 允许这么写）
_CLAUSE_SPLIT_RE = re.compile(r"[。；;，,\n]")
_NEGATION_HINTS = ("未提及", "未说明")
_DIGIT_TERM_RE = re.compile(r"\d+(?:\.\d+)?")


def numbers(text: str) -> set:
    return {float(m) for m in _NUMBER_RE.findall(text or "")}


def fmt(nums: set) -> str:
    return "{" + ", ".join(f"{n:g}" for n in sorted(nums)) + "}"


def _squash(text: str) -> str:
    """去掉所有空白，让「3 倍」能命中「3倍」、「8 天」命中「8天」。"""
    return re.sub(r"\s+", "", text or "").replace("\u3000", "")


def _strip_negated_clauses(text: str) -> str:
    """丢掉含「未提及 / 未说明」的整句子句。

    prompt 规则 2 允许模型写「每月上限：未提及」，这是**合规输出**；
    若直接查禁词会把「每月」误判成编造。与 ensure_extractable 把占位词当空的思路一致。
    """
    kept = [
        clause for clause in _CLAUSE_SPLIT_RE.split(text or "")
        if not any(hint in clause for hint in _NEGATION_HINTS)
    ]
    return "\n".join(kept)


def _match_forbidden(haystack: str, term: str) -> bool:
    """haystack 已去空白；纯数字按独立数字匹配，避免 200 命中 1200 / 500 命中 1500。"""
    if _DIGIT_TERM_RE.fullmatch(term):
        return re.search(r"(?<!\d){}(?!\d)".format(re.escape(term)), haystack) is not None
    return term in haystack


def hit_forbidden(text: str, forbidden) -> list:
    """返回 content 里命中的禁词。"""
    haystack = _squash(_strip_negated_clauses(text))
    hits = []
    for term in forbidden or ():
        cleaned_term = _squash(term)
        if cleaned_term and _match_forbidden(haystack, cleaned_term):
            hits.append(term)
    return hits


def validate_samples() -> list:
    """启动自检：用户自己的纠正里不能出现该样本的禁词，否则这条永远会失败。"""
    problems = []
    for idx, (_, _, correction, source, _, forbidden) in enumerate(SAMPLES, 1):
        for term in forbidden or ():
            if _match_forbidden(_squash(correction), _squash(term)):
                problems.append(f"样本 {idx}（{source}）：纠正原文里就有禁词「{term}」")
    return problems


def check_one(question, answer, correction, kind, forbidden, llm):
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

    bad = hit_forbidden(content, forbidden)
    if bad:
        return False, warnings, f"出现了纠正里没说的内容 {bad}；{detail}"
    return True, warnings, detail


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1, help="每条样本跑几次（默认 1）")
    args = parser.parse_args()
    repeat = max(1, args.repeat)

    # 启动自检：纠正原文里不能有该样本的禁词，否则永远失败、白花调用费
    problems = validate_samples()
    if problems:
        print("✗ 样本表自相矛盾，未开始调用 LLM：")
        for p in problems:
            print(f"  · {p}")
        return 2

    llm = get_llm()
    print("=" * 74)
    print(f"样本 {len(SAMPLES)} 条 × 每条跑 {repeat} 次（缓存已关，测真实提取）")
    print("=" * 74)

    failures = 0
    unstable = []
    for i, (question, answer, correction, source, kind, forbidden) in enumerate(SAMPLES, 1):
        tag = {"correct": "✅ 正确", "trap": "⚠ 陷阱", "empty": "⛔ 空内容"}[kind]
        print(f"\n[{i:>2}] {tag} · {source}")
        print(f"     纠正：{correction}")
        if forbidden:
            print(f"     禁词：{'、'.join(forbidden)}")
        passed = 0
        for run in range(1, repeat + 1):
            try:
                ok, warnings, detail = check_one(
                    question, answer, correction, kind, forbidden, llm
                )
            except Exception as e:                      # noqa: BLE001
                ok, warnings, detail = False, [], f"调用异常：{type(e).__name__}: {e}"
            passed += 1 if ok else 0
            mark = "PASS" if ok else "FAIL"
            suffix = f"（第 {run}/{repeat} 次）" if repeat > 1 else ""
            print(f"     [{mark}]{suffix} {detail}")
            for w in warnings:
                print(f"       ⚠ 警告：{w}")
        # 标准：必须 repeat 次全过；部分通过记为「不稳定」
        if repeat > 1:
            print(f"     → {passed}/{repeat} 次通过")
            if 0 < passed < repeat:
                unstable.append(i)
                print("       ⚠ 不稳定：同一输入多次结果不一致，需记录并排查")
        failures += repeat - passed

    print("\n" + "=" * 74)
    total = len(SAMPLES) * repeat
    if failures:
        print(f"✗ {failures}/{total} 次未通过（标准：每条必须 {repeat}/{repeat} 全过）")
        if unstable:
            print(f"   不稳定样本：{unstable}")
    else:
        print(f"✓ 全部通过（{total}/{total}，每条 {repeat}/{repeat}）")
    print("\n人工复核（自动校验只比数字，覆盖不了语义）：")
    print("  · content 有没有出现「用户纠正原文里找不到」的事实（不只数字）")
    print("  · scope 是否收到了正确的范围（不该一律「全员」）")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
