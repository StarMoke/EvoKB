#!/usr/bin/env python3
"""Day 33：给五组测试集答案算 RAGAS faithfulness（批量、带并发）。

## 为什么单独一个脚本

`app/prereview/scoring.py` 是**单条**打分（预审给候选排序用），一次一条、串行。
这里要打 5 组 × 40 题 = 200 条，按 5.4 秒/条串行要 18 分钟；开 4 并发降到 5 分钟左右。

## 输入从哪来

`exp_<组>_s<seed>_eval_test_ctx.json`（`--out-suffix ctx` 跑出来的评估结果）。
必须带 `contexts` 字段——那是喂给回答 prompt 的 top-k 正文。用引用片段的 200 字摘要凑合会偏低分。

## 口径

- 只算 **faithfulness**（答案是否忠于检索上下文）。`answer_relevancy` 不再算：
  它衡量「切题」，对「答对了没有」没有增量信息，却要再付一次 LLM 调用。
- **缺口类天然低分**（拒答的答案本身没什么可忠于的）：这是 ADR 0010 已记录的已知现象，
  所以报告里按题型分开看，不拿总均值下结论。
- 分数只做参考，**不设硬阈值**（ADR 0001 / ADR 0010）。

用法：
    uv run python experiments/eval_faithfulness.py --seed 42 --suffix ctx
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.prereview.scoring import get_metrics  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

RESULTS = _ROOT / "experiments" / "results"
GROUPS = ("A", "B", "C", "C-auto", "D")
CATEGORIES = ("answerable", "gap", "outdated", "no_answer")


def eval_path(group: str, seed: int, suffix: Optional[str]) -> Path:
    tail = f"_{suffix}" if suffix else ""
    return RESULTS / f"exp_{group}_s{seed}_eval_test{tail}.json"


def load_records(group: str, seed: int, suffix: Optional[str]) -> List[dict]:
    path = eval_path(group, seed, suffix)
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload.get("records", [])


async def score_one(metric, record: dict, sem: asyncio.Semaphore) -> dict:
    contexts = [c for c in (record.get("contexts") or []) if c and c.strip()]
    base = {
        "qid": record["qid"],
        "type": record["type"],
        "outcome": record.get("outcome"),
        "answer_status": record.get("answer_status"),
    }
    if not contexts:
        return {**base, "faithfulness": None, "error": "没有上下文（检索为空或全是经验）"}

    async with sem:
        try:
            value = await metric.ascore(
                user_input=record["question"],
                response=record["answer"],
                retrieved_contexts=contexts,
            )
            return {**base, "faithfulness": float(value.value), "error": None}
        except Exception as exc:  # noqa: BLE001 —— 单条失败不毁整批
            return {**base, "faithfulness": None,
                    "error": f"{type(exc).__name__}: {str(exc)[:150]}"}


def _stats(values: List[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 4),
        "median": round(statistics.median(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
    }


def summarize_scores(records: List[dict]) -> dict:
    """按组 / 题型 / outcome 汇总（纯函数，可单测）。缺失分数单独计数，不当 0 分。"""
    by_group: Dict[str, List[dict]] = {}
    for r in records:
        by_group.setdefault(r["group"], []).append(r)

    summary: Dict[str, dict] = {}
    for group, rows in by_group.items():
        scored = [r for r in rows if r.get("faithfulness") is not None]
        entry = {
            "total": len(rows),
            "scored": len(scored),
            "failed": len(rows) - len(scored),
            "all": _stats([r["faithfulness"] for r in scored]),
            "by_type": {},
            "by_outcome": {},
        }
        for cat in CATEGORIES:
            cat_rows = [r for r in scored if r["type"] == cat]
            entry["by_type"][cat] = _stats([r["faithfulness"] for r in cat_rows])
        for outcome in ("correct", "refused", "wrong", "unjudged"):
            out_rows = [r for r in scored if r.get("outcome") == outcome]
            entry["by_outcome"][outcome] = _stats([r["faithfulness"] for r in out_rows])
        summary[group] = entry
    return summary


def _cell(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.3f}"


def print_table(summary: dict, error_count: Dict[str, int]) -> None:
    print("\n" + "=" * 88)
    print("RAGAS faithfulness（答案是否忠于检索上下文；缺口类天然偏低，见 ADR 0010）")
    print("=" * 88)
    print(f"{'组':<8}{'n':>4}{'已打分':>7}{'失败':>5}{'均值':>8}{'中位':>8}{'最小':>8}{'最大':>8}")
    for group in GROUPS:
        s = summary.get(group)
        if not s:
            continue
        a = s["all"]
        print(f"{group:<8}{s['total']:>4}{s['scored']:>7}{s['failed']:>5}"
              f"{_cell(a['mean']):>8}{_cell(a['median']):>8}"
              f"{_cell(a['min']):>8}{_cell(a['max']):>8}")

    print("\n按题型（均值 / 已打分）：")
    print(f"{'组':<8}" + "".join(f"{c:>14}" for c in ("可答", "缺口", "过时", "无答案")))
    for group in GROUPS:
        s = summary.get(group)
        if not s:
            continue
        cells = [f"{_cell(s['by_type'][cat]['mean'])}/{s['by_type'][cat]['n']}"
                 for cat in CATEGORIES]
        print(f"{group:<8}" + "".join(f"{c:>14}" for c in cells))

    print("\n按 outcome（correct / refused / wrong 的均值）：")
    for group in GROUPS:
        s = summary.get(group)
        if not s:
            continue
        cells = [f"{oc}={_cell(s['by_outcome'][oc]['mean'])}({s['by_outcome'][oc]['n']})"
                 for oc in ("correct", "refused", "wrong")]
        print(f"{group:<8}" + "  ".join(cells))

    bad = {k: v for k, v in error_count.items() if v}
    if bad:
        print("\n失败/跳过原因分布：")
        for reason, count in sorted(bad.items(), key=lambda kv: -kv[1]):
            print(f"  {count:>3}  {reason[:100]}")


async def main_async(args) -> int:
    groups = [g.strip() for g in args.groups.split(",") if g.strip()]
    records: List[dict] = []
    for group in groups:
        rows = load_records(group, args.seed, args.suffix)
        if not rows:
            print(f"⚠ 跳过 {group}：找不到 {eval_path(group, args.seed, args.suffix).name}"
                  f"（先用 --out-suffix ctx 跑一遍 eval）")
            continue
        for r in rows:
            records.append({**r, "group": group})
    if not records:
        raise SystemExit("✗ 没有任何记录可打分")

    print(f"开始打分：{len(records)} 条，并发 {args.concurrency}，模型 {args.model}")
    metric = get_metrics()["faithfulness"]
    sem = asyncio.Semaphore(args.concurrency)

    started = time.perf_counter()
    scored = await asyncio.gather(*(score_one(metric, r, sem) for r in records))
    elapsed = time.perf_counter() - started

    error_count: Dict[str, int] = {}
    for row, result in zip(records, scored):
        row.update(result)
        if result.get("error"):
            key = result["error"].split(":")[0]
            error_count[key] = error_count.get(key, 0) + 1

    summary = summarize_scores(records)
    out = Path(args.out)
    if not out.is_absolute():
        out = _ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "meta": {
            "day": 33,
            "seed": args.seed,
            "suffix": args.suffix,
            "groups": groups,
            "records": len(records),
            "concurrency": args.concurrency,
            "elapsed_sec": round(elapsed, 1),
            "model": args.model,
            "metric": "faithfulness",
            "note": "缺口类答案本身没什么可忠于的，faithfulness 天然偏低（ADR 0010）；不设硬阈值",
            "source_files": {g: eval_path(g, args.seed, args.suffix).name for g in groups},
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
        "summary": summary,
        "error_count": error_count,
        "records": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print_table(summary, error_count)
    print(f"\n结果已保存：{out.relative_to(_ROOT)}｜用时 {elapsed:.0f}s")
    return 0


def main(argv=None) -> int:
    ensure_utf8_stdout()
    ap = argparse.ArgumentParser(description="Day 33 RAGAS faithfulness 批量打分")
    ap.add_argument("--groups", default="A,B,C,C-auto,D")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--suffix", default="ctx", help="eval 结果文件名后缀（默认 ctx）")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", default="experiments/results/faithfulness_d33.json")
    ap.add_argument("--model", default="deepseek-chat")
    return asyncio.run(main_async(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
