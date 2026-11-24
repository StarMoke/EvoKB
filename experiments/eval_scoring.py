#!/usr/bin/env python3
r"""Day 23 验收：证据核对 + RAGAS 打分在**调参集**上的表现（不碰留存集）。

产出三样：
1. 证据核对（三条规则）的通过率，按「答错类错误 / 答错类正确 / 缺口类」分开
2. RAGAS faithfulness / answer_relevancy 的分布 —— 只验证「能不能当排序信号」，不设硬阈值
3. 逐条结果 `experiments/results/scoring_tune.jsonl`（Day 24 要按类统计用）

两个已知口径：
- **证据核对里的 `related_chunks` 用本次检索结果代替**：真实场景来自纠正时的
  `qa_records.retrieved_chunks.retrieved`，但 Day 21 的数据集不存检索历史；
  不代替的话 R1（悬空证据）会 100% 失败，指标就没意义了。
- **RAGAS 分数不进 block**（设计 §4.4）：缺口类没有可对照上下文，faithfulness 天然偏低。
  这里只看方向：错误纠正文的 faithfulness 应当低于正确纠正。

用法:
  uv run python experiments/eval_scoring.py --limit 3   # 小样，先看耗时与方向
  uv run python experiments/eval_scoring.py             # 全量调参集
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.experiences.compare import experience_text  # noqa: E402
from app.prereview.conflict import retrieve_chunks  # noqa: E402
from app.prereview.evidence import check_evidence  # noqa: E402
from app.prereview.scoring import (  # noqa: E402
    METRIC_ANSWER_RELEVANCY,
    METRIC_FAITHFULNESS,
    get_metrics,
    score_candidate,
)
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DATA = _PROJECT_ROOT / "data" / "corrections" / "labeled.jsonl"
RESULTS = _PROJECT_ROOT / "experiments" / "results"
KB_ID = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"  # Day5 实验库（9 份入库文档 / 135 chunks）
SUBSET_LABEL = {
    ("wrong", False): "答错类+错误纠正",
    ("wrong", True): "答错类+正确纠正",
    ("missing", False): "缺口类+错误纠正",
    ("missing", True): "缺口类+正确纠正",
}
CONCURRENCY = 4


def load_tune(limit: int) -> list[dict]:
    records = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec["split"] == "tune":
            records.append(rec)
    return records[:limit] if limit else records


async def run_one(rec: dict, semaphore: asyncio.Semaphore, prior: dict | None = None) -> dict:
    candidate = experience_text(rec["origin"], "", rec["correction"])
    chunks = retrieve_chunks(KB_ID, candidate, related_chunk_ids=None)
    contents = {c["chunk_id"]: c["content"] for c in chunks}
    evidence = check_evidence(
        rec["origin"],
        rec["correction"],
        related_chunk_ids=list(contents.keys()),
        chunk_loader=lambda ids: {cid: contents[cid] for cid in ids if cid in contents},
        kb_id=KB_ID,
    )
    cached = (prior or {}).get(rec["cid"])
    if cached and "faithfulness" in cached:
        scores = {
            METRIC_FAITHFULNESS: cached["faithfulness"],
            METRIC_ANSWER_RELEVANCY: cached["answer_relevancy"],
            "error": cached["error"],
        }
    else:
        async with semaphore:
            scores = await score_candidate(
                rec["origin"], rec["correction"], list(contents.values())
            )
    return {
        "cid": rec["cid"],
        "kp_id": rec["kp_id"],
        "type": rec["type"],
        "origin_type": rec["origin_type"],
        "is_correct": rec["is_correct"],
        "subset": SUBSET_LABEL[(rec["type"], rec["is_correct"])],
        "n_chunks": len(chunks),
        "evidence_passed": evidence.passed,
        "evidence_failures": [f["rule"] for f in evidence.failures],
        "evidence_warnings": [w["rule"] for w in evidence.warnings],
        "shared_words": evidence.detail.get("shared_words", [])[:6],
        "repeat_ratio": evidence.detail.get("repeat_ratio"),
        "faithfulness": scores[METRIC_FAITHFULNESS],
        "answer_relevancy": scores[METRIC_ANSWER_RELEVANCY],
        "error": scores["error"],
    }


def summarize(rows: list[dict]) -> None:
    print("\n" + "=" * 84)
    print(f"Day 23 验收（调参集 {len(rows)} 条）")
    print("-" * 84)
    print(f"{'子集':<18}{'条数':>5}{'证据通过':>9}{'faith 均值':>11}{'faith 中位':>11}"
          f"{'rel 均值':>10}{'打分失败':>9}")

    by_subset: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_subset[row["subset"]].append(row)
    for subset, items in by_subset.items():
        faith = [r["faithfulness"] for r in items if r["faithfulness"] is not None]
        rel = [r[METRIC_ANSWER_RELEVANCY] for r in items if r[METRIC_ANSWER_RELEVANCY] is not None]
        passed = sum(1 for r in items if r["evidence_passed"])
        failed = sum(1 for r in items if r["error"])
        print(f"{subset:<18}{len(items):>5}{passed:>9}{statistics.mean(faith):>11.3f}"
              if faith else f"{subset:<18}{len(items):>5}{passed:>9}{'-':>11}", end="")
        print(f"{statistics.median(faith):>11.3f}" if faith else f"{'-':>11}", end="")
        print(f"{statistics.mean(rel):>10.3f}" if rel else f"{'-':>10}", end="")
        print(f"{failed:>9}")

    print("-" * 84)
    print("证据核对失败规则分布：",
          dict(Counter(rule for r in rows for rule in r["evidence_failures"])))
    print("证据核对提醒（R2 不 block）：",
          dict(Counter(rule for r in rows for rule in r.get("evidence_warnings", []))))
    wrong_bad = [r["faithfulness"] for r in rows
                 if r["subset"] == "答错类+错误纠正" and r["faithfulness"] is not None]
    wrong_ok = [r["faithfulness"] for r in rows
                if r["subset"] == "答错类+正确纠正" and r["faithfulness"] is not None]
    if wrong_bad and wrong_ok:
        mean_bad = statistics.mean(wrong_bad)
        mean_ok = statistics.mean(wrong_ok)
        verdict = "方向正确（错误更低）" if mean_bad < mean_ok else "方向相反，需排查"
        print(f"排序信号方向：答错类错误纠正 faith 均值 {mean_bad:.3f}"
              f"  vs  正确纠正 {mean_ok:.3f}  → {verdict}")
    print("提醒：faithfulness 不进 block（设计 §4.4），这里只验证它能不能当排序信号。")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="tune", choices=["tune", "heldout"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(RESULTS / "scoring_tune.jsonl"))
    ap.add_argument("--reuse-scores", action="store_true",
                    help="复用已有结果里的 RAGAS 分数，只重算证据核对（改规则后快速回归用）")
    args = ap.parse_args()
    if args.split != "tune":
        raise SystemExit("拒绝：本脚本只允许 --split tune（留存集留给 Day 24 用一次）")

    records = load_tune(args.limit)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prior: dict = {}
    if args.reuse_scores and out_path.exists():
        prior = {row["cid"]: row for row in
                 (json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()
                  if line.strip())}
        print(f"复用 {len(prior)} 条已有分数（只重算证据核对）")

    print(f"待跑 {len(records)} 条" + ("" if prior else "（首次会再加载一份 bge，约 40 秒）"))
    if not prior:
        get_metrics()

    async def _all() -> list[dict]:
        semaphore = asyncio.Semaphore(CONCURRENCY)
        tasks = [asyncio.create_task(run_one(rec, semaphore, prior)) for rec in records]
        done = []
        for i, coro in enumerate(asyncio.as_completed(tasks), 1):
            row = await coro
            done.append(row)
            mark = "✓" if row["evidence_passed"] else "✗"
            faith = "-" if row["faithfulness"] is None else f"{row['faithfulness']:.3f}"
            rel = "-" if row["answer_relevancy"] is None else f"{row['answer_relevancy']:.3f}"
            print(f"[{i}/{len(records)}] {row['cid']:12s} 证据{mark} faith={faith} rel={rel}")
        return done

    t0 = time.time()
    rows = asyncio.run(_all())
    print(f"\n用时 {time.time() - t0:.0f}s")

    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    summarize(rows)
    print(f"\n结果写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
