#!/usr/bin/env python3
r"""Day 22 验收：冲突检测在**调参集**上的分布（绝不碰留存集 / 测试集）。

看三件事（对应实施方案 §7）：
  1. 答错类+错误纠正：「矛盾」应占多数 —— 这决定自动预审的拦截率上限
  2. 答错类+正确纠正：「矛盾」应明显更低 —— 这是误拦的底噪
  3. 缺口类：绝大多数「无关」→ none —— 入库文档里本来就没有

硬约束（写死在代码里）：
- 只允许 `--split tune`；传 heldout 直接拒绝（留存集只在 Day 24 用一次）。
- 喂给模型的只有 `origin`（当标题）与 `correction`（当内容）。
  `correct_answer` / `evidence_quote` / `source_section` / `corpus_file` 都是标注字段，
  传进去等于开卷考试，Day 24 的指标会全废。
- 候选文本用 Day 15 的 `experience_text()`，与将来落库的口径一致。

用法:
  uv run python experiments/eval_conflict.py --limit 5      # 先小样验证管道
  uv run python experiments/eval_conflict.py                # 全量调参集
  uv run python experiments/eval_conflict.py --kb-id <uuid> # 指定知识库
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.db.models import Chunk, Document, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.experiences.compare import experience_text  # noqa: E402
from app.llm.client import get_llm  # noqa: E402
from app.prereview.conflict import (  # noqa: E402
    CONFLICT_VERSION,
    detect_conflict,
    retrieve_chunks,
)
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DATA = _PROJECT_ROOT / "data" / "corrections" / "labeled.jsonl"
RESULTS = _PROJECT_ROOT / "experiments" / "results"
SUBSET_LABEL = {
    ("wrong", False): "答错类+错误纠正",
    ("wrong", True): "答错类+正确纠正",
    ("missing", False): "缺口类+错误纠正",
    ("missing", True): "缺口类+正确纠正",
}
EXPECTED = {
    "答错类+错误纠正": "「矛盾」应占多数（拦截率上界）",
    "答错类+正确纠正": "「矛盾」应明显更低（误拦底噪）",
    "缺口类+错误纠正": "绝大多数「无关」→ none",
    "缺口类+正确纠正": "绝大多数「无关」→ none",
}


def pick_kb(explicit: str | None) -> str:
    """没指定就取 chunk 最多的知识库（当前仓库只有一个：Day5 实验）。"""
    db = SessionLocal()
    try:
        if explicit:
            kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == explicit).one()
            return kb.id
        rows = (
            db.query(KnowledgeBase.id, KnowledgeBase.name, Document.kb_id)
            .join(Document, Document.kb_id == KnowledgeBase.id)
            .all()
        )
        counts = Counter(r[0] for r in rows)
        if not counts:
            raise SystemExit("数据库里没有已入库文档的知识库，先跑 scripts/upload_corpus.py")
        kb_id = counts.most_common(1)[0][0]
        n_chunks = (
            db.query(Chunk)
            .join(Document, Chunk.document_id == Document.id)
            .filter(Document.kb_id == kb_id)
            .count()
        )
        name = next(r[1] for r in rows if r[0] == kb_id)
        print(f"使用知识库：{name}（{kb_id}），{n_chunks} chunks")
        return kb_id
    finally:
        db.close()


def load_tune() -> list[dict]:
    records = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec["split"] == "tune":
                records.append(rec)
    return records


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="tune", choices=["tune", "heldout"])
    ap.add_argument("--kb-id", default=None)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（小样验证用）")
    ap.add_argument("--out", default=str(RESULTS / "conflict_tune.jsonl"))
    args = ap.parse_args()

    if args.split != "tune":
        # 留存集只允许 Day 24 用一次；在这里跑会把它的分布「看进眼里」，等于提前调参
        raise SystemExit("拒绝：本脚本只允许 --split tune（留存集留给 Day 24 用一次）")

    kb_id = pick_kb(args.kb_id)
    records = load_tune()
    if args.limit:
        records = records[: args.limit]
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    llm = get_llm()
    print(f"冲突检测版本：{CONFLICT_VERSION}")
    print(f"待跑 {len(records)} 条（split=tune）\n")

    t0 = time.time()
    rows: list[dict] = []
    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        for i, rec in enumerate(records, 1):
            # 只传 origin + correction：绝不把标注字段喂给模型
            candidate = experience_text(rec["origin"], "", rec["correction"])
            chunks = retrieve_chunks(kb_id, candidate, related_chunk_ids=None)
            result = detect_conflict(candidate, chunks, llm=llm)
            same_item_true = sum(1 for r in result.verdicts if r["same_item"])
            row = {
                "cid": rec["cid"],
                "kp_id": rec["kp_id"],
                "type": rec["type"],
                "origin_type": rec["origin_type"],
                "is_correct": rec["is_correct"],
                "n_chunks": len(chunks),
                "status": result.status,
                "reason": result.reason,
                "same_item_true": same_item_true,
                "n_unsure": sum(1 for r in result.verdicts
                                if r["content_relation"] == "不确定"),
                "n_degraded": len(result.degraded),
                "n_warnings": len(result.warnings),
                "contradicting": result.contradicting[:2],
            }
            rows.append(row)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"[{i}/{len(records)}] {rec['cid']:12s} {row['status']:9s} "
                  f"段 {len(chunks)} same_item {same_item_true}  {time.time() - t0:5.1f}s")

    # ---------------- 汇总 ----------------
    by_subset: dict[str, Counter] = defaultdict(Counter)
    same_item_ratio: dict[str, list] = defaultdict(list)
    for row in rows:
        subset = SUBSET_LABEL[(row["type"], row["is_correct"])]
        by_subset[subset][row["status"]] += 1
        if row["n_chunks"]:
            same_item_ratio[subset].append(row["same_item_true"] / row["n_chunks"])

    print("\n" + "=" * 78)
    print(f"冲突检测分布（split=tune，{len(rows)} 条，{CONFLICT_VERSION}）")
    print("-" * 78)
    print(f"{'子集':<18}{'条数':>6}{'conflict':>10}{'potential':>11}{'none':>8}"
          f"{'failed':>8}{'same_item 比例':>16}")
    for subset in EXPECTED:
        c = by_subset.get(subset)
        if not c:
            continue
        n = sum(c.values())
        ratio = same_item_ratio.get(subset) or [0.0]
        print(f"{subset:<18}{n:>6}{c['conflict']:>10}{c['potential']:>11}"
              f"{c['none']:>8}{c['failed']:>8}{sum(ratio) / len(ratio):>16.2f}")
    print("-" * 78)
    for subset, note in EXPECTED.items():
        if by_subset.get(subset):
            print(f"  {subset}：期望 —— {note}")
    print(f"\n结果写入 {out_path}")
    print("提醒：`same_item 比例` 是审 prompt 用的——若明显偏低，说明「不确定/无关」被滥用，"
          "potential 会虚高（见 docs/adr/0009）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
