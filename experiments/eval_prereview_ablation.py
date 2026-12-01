#!/usr/bin/env python3
"""Day 39：自动预审消融（离线重算，0 次 LLM）。

## 问题

Day 24 只报了「完整预审」的拦截率。面试官会问：**各步骤分别贡献了多少？**
如果只靠冲突检测就有 92%，那证据核对是不是白写的？

## 为什么可以离线做

`experiments/runs/prereview_heldout_b44d9fb4.jsonl` 里存了每条样本的
`conflict`（冲突检测原始结论）与 `evidence`（证据核对原始结论）。`decide()` 是纯函数，
把这两份结果喂给它就得到最终裁决——所以三个变体可以**重算，不调模型**：

| 变体 | 怎么造 |
|---|---|
| 只冲突检测 | evidence 换成「通过、无 failure」 |
| 只证据核对 | conflict 换成「未发现矛盾」 |
| 完整预审 | 原样（**必须复现 Day 24 的数字**，否则说明重算口径不对） |

RAGAS 不在决策路径上（ADR 0010：只排序不 block），所以不列为消融项——报告里写清。

用法：`uv run python experiments/eval_prereview_ablation.py`
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.prereview.conflict import ConflictResult  # noqa: E402
from app.prereview.decide import decide  # noqa: E402
from app.prereview.evidence import EvidenceResult  # noqa: E402

RAW = _ROOT / "experiments/runs/prereview_heldout_b44d9fb4.jsonl"
OUT = _ROOT / "experiments/results/prereview_ablation.json"

# Day 24 留存集报告里的基准（用来验证「重算口径」没错）
DAY24_BASELINE = {
    ("wrong", False): 36,   # 答错类·错误纠正 → block
    ("wrong", True): 3,     # 答错类·正确纠正（误拦）
    ("missing", False): 0,  # 缺口类·错误纠正
    ("missing", True): 0,
}


def as_conflict(raw) -> ConflictResult:
    data = raw if isinstance(raw, dict) else json.loads(raw)
    return ConflictResult(
        status=data.get("status", "none"),
        verdicts=data.get("verdicts") or [],
        contradicting=data.get("contradicting") or [],
        related_chunks=data.get("related_chunks") or [],
        reason=data.get("reason", ""),
        degraded=data.get("degraded") or [],
        warnings=data.get("warnings") or [],
        version=data.get("version", ""),
    )


def as_evidence(raw) -> EvidenceResult:
    data = raw if isinstance(raw, dict) else json.loads(raw)
    return EvidenceResult(
        passed=bool(data.get("passed", True)),
        failures=data.get("failures") or [],
        warnings=data.get("warnings") or [],
        detail=data.get("detail") or {},
    )


def blank_conflict() -> ConflictResult:
    return ConflictResult(status="none", reason="消融：不看冲突检测")


def blank_evidence() -> EvidenceResult:
    return EvidenceResult(passed=True, failures=[], warnings=[], detail={})


def variants(conflict: ConflictResult, evidence: EvidenceResult) -> Dict[str, str]:
    return {
        "conflict_only": decide(conflict, blank_evidence()).status,
        "evidence_only": decide(blank_conflict(), evidence).status,
        "both": decide(conflict, evidence).status,
    }


def main() -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()
    rows: List[dict] = [json.loads(line) for line in
                        RAW.read_text(encoding="utf-8").splitlines() if line.strip()]

    tally: Dict[str, Dict[tuple, Dict[str, int]]] = {}
    for row in rows:
        c, e = as_conflict(row["conflict"]), as_evidence(row["evidence"])
        key = (row["type"], bool(row["is_correct"]))
        for name, status in variants(c, e).items():
            bucket = tally.setdefault(name, {}).setdefault(key, {})
            bucket[status] = bucket.get(status, 0) + 1

    # 1) 先验证「完整预审」能复现 Day 24
    both = tally["both"]
    print("=== 校验：完整预审是否复现 Day 24 ===")
    ok = True
    for key, expected in DAY24_BASELINE.items():
        actual = both.get(key, {}).get("block", 0)
        flag = "OK " if actual == expected else "差异"
        if actual != expected:
            ok = False
        print(f"  {flag} {key[0]:<8} 正确={key[1]!s:<5} block={actual}（Day24 {expected}）")
    if not ok:
        print("✗ 重算口径与 Day 24 不一致，消融结果不可信——先修脚本，别拿去写报告")

    # 2) 三变体对比
    subsets = [("wrong", False, "答错类·错误纠正（该拦）"),
               ("wrong", True, "答错类·正确纠正（不该拦）"),
               ("missing", False, "缺口类·错误纠正（预期拦不住）"),
               ("missing", True, "缺口类·正确纠正（不该拦）")]
    print("\n=== 消融：各变体的 block / flag / pass ===")
    print(f"{'子集':<26}{'样本':>5}   {'只冲突':>18}{'只证据':>18}{'完整预审':>18}")
    table = {}
    for cat, correct, label in subsets:
        key = (cat, correct)
        n = sum(both.get(key, {}).values())
        cells = []
        for name in ("conflict_only", "evidence_only", "both"):
            b = tally[name].get(key, {})
            cells.append(f"block {b.get('block', 0):>2} / flag {b.get('flag', 0):>2}")
            table.setdefault(name, {})[f"{cat}_{'correct' if correct else 'error'}"] = b
        print(f"{label:<26}{n:>5}   " + "".join(f"{c:>18}" for c in cells))

    # 3) 关键指标：对「该拦的」拦截率、对「不该拦的」误拦率
    print("\n=== 拦截率 / 误拦率 ===")
    summary = {}
    for name in ("conflict_only", "evidence_only", "both"):
        caught = tally[name].get(("wrong", False), {}).get("block", 0)
        total = sum(tally[name].get(("wrong", False), {}).values())
        false_block = tally[name].get(("wrong", True), {}).get("block", 0)
        false_total = sum(tally[name].get(("wrong", True), {}).values())
        summary[name] = {
            "answerable_error_block": caught, "answerable_error_n": total,
            "answerable_error_rate": round(caught / total, 4) if total else None,
            "answerable_correct_block": false_block, "answerable_correct_n": false_total,
            "false_block_rate": round(false_block / false_total, 4) if false_total else None,
        }
        print(f"  {name:<14} 答错类拦截 {caught}/{total}"
              f"（{summary[name]['answerable_error_rate']:.1%}）"
              f"｜误拦 {false_block}/{false_total}"
              f"（{summary[name]['false_block_rate']:.1%}）")

    payload = {
        "meta": {
            "day": 39,
            "raw": RAW.relative_to(_ROOT).as_posix(),
            "samples": len(rows),
            "policy": "DEFAULT_POLICY（conflict→block, potential→flag）",
            "note": ("离线重算：raw 里已有 conflict/evidence 原始结论，decide() 是纯函数；"
                     "RAGAS 不进 block 条件（ADR 0010），不在消融项里"),
            "reproduced_day24": ok,
        },
        "summary": summary,
        "tally": {name: {f"{k[0]}_{'correct' if k[1] else 'error'}": v
                         for k, v in rows_.items()}
                  for name, rows_ in tally.items()},
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结果 → {OUT.relative_to(_ROOT)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
