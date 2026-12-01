#!/usr/bin/env python3
"""Day 38：检索质量指标（Recall@k / MRR / NDCG@k），不依赖人工标注。

## 为什么需要它

报告里只有端到端答对率（LLM judge），没法区分「检索没召回」和「召回了但没用好」。
Recall@k / NDCG@k 补上检索这一端（设计文档 §7.1「评测 ≠ 验证」的完整化）。

## 相关集怎么来的（不靠人标）

题集的 `source_section` 里有小节编号（如 `2.1`），`chunks.header_path` 里也有（如
`差旅管理制度 > 第二章 出差申请 > 2.1 申请流程`）。取编号 token，在**同 doc_key** 的 chunk 里匹配。
实测（Day 38 探针，9 份 v1 库）：
- `answerable` 14/15、`outdated` 5/5 可自动标注；
- `gap` / `no_answer` **0/15、0/5 —— 不是匹配失败，是它们的正确答案就是「库里没有」**，
  Recall 对它们无定义，所以**只评 answerable + outdated**；
- 剩下 1 题（`T-A-05`，小节无编号）用 `MANUAL_RELEVANCE` 兜底。

**标注覆盖率必须一起报**：没对上的题不进分母，否则数字虚高。

## 用法（每个 run 目录一次，必须在同一环境变量下）

```powershell
$env:DATABASE_URL="sqlite:///D:/evokb/experiments/runs/day31/A_s42/evokb.db"
$env:CHROMA_PATH="D:/evokb/experiments/runs/day31/A_s42/chroma"
uv run python experiments/eval_retrieval.py \
  --run-dir experiments/runs/day31/A_s42 \
  --out experiments/results/retrieval_A_s42.json
```
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Set

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

QUESTION_DIR = _ROOT / "data" / "questions"
CATEGORIES = ("answerable", "outdated")   # gap / no_answer 的 Recall 无定义

# 自动匹配对不上的题（小节标题里没有编号），用「文档编号 + header 子串」手工指定。
# 不能用 chunk_id：每次入库都是新 UUID，跨 run 目录对不上。
MANUAL_HEADER_HINTS: Dict[str, tuple] = {
    "T-A-05": ("HR-2024-003", "旷工处理"),
}

NUM = re.compile(r"\d+(?:\.\d+)+")


def norm(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").replace("＞", ">").replace("　", " "))


def key_token(section: str) -> str:
    tokens = NUM.findall(section or "")
    return tokens[-1] if tokens else ""


def load_relevance(db_path: Path) -> tuple:
    """返回 ({qid: set(chunk_id)}, {qid: 说明}) —— 相关集来自小节编号匹配。"""
    con = sqlite3.connect(db_path)
    rows = con.execute(
        "select c.id, c.header_path, d.doc_key from chunks c join documents d on d.id=c.document_id"
    ).fetchall()
    con.close()
    by_doc: Dict[str, List] = {}
    for cid, header, doc_key in rows:
        by_doc.setdefault(doc_key or "", []).append((cid, norm(header or "")))

    relevance: Dict[str, Set[str]] = {}
    for split in ("test",):
        for line in (QUESTION_DIR / f"{split}.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            qid = item["qid"]
            doc_key = (item.get("source_doc") or "").split(" ")[0]
            if qid in MANUAL_HEADER_HINTS:
                want_doc, want_header = MANUAL_HEADER_HINTS[qid]
                hits = {cid for cid, header in by_doc.get(want_doc, [])
                        if norm(want_header) in header}
                if hits:
                    relevance[qid] = hits
                continue
            tok = key_token(item.get("source_section") or "")
            if not tok or not doc_key:
                continue
            hits = {cid for cid, header in by_doc.get(doc_key, [])
                    if re.search(rf"(?<![\d.]){re.escape(tok)}(?![\d.])", header)}
            if hits:
                relevance[qid] = hits
    return relevance, {}


def ndcg_at_k(ranked: List[str], relevant: Set[str], k: int) -> float:
    """二值相关 + 单一相关集：DCG/IDCG，IDCG 取「理想情况前 |relevant| 个都是相关」。"""
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ranked[:k]) if cid in relevant)
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return dcg / idcg if idcg else 0.0


def main(argv=None) -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()
    ap = argparse.ArgumentParser(description="Day 38 检索质量指标")
    ap.add_argument("--run-dir", required=True, help="实验 run 目录（含 evokb.db 与 chroma/）")
    ap.add_argument("--group", help="只用于给结果打标签（默认取目录名）")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    run_dir = (_ROOT / args.run_dir).resolve()
    db_path = run_dir / "evokb.db"
    if not db_path.exists():
        raise SystemExit(f"✗ 找不到 {db_path}")

    # 环境必须指向这个 run 目录（向量库单例在 import 时就定型）
    from app.config import settings
    if run_dir.as_posix().lower() not in settings.database_url.lower():
        raise SystemExit(
            "✗ 环境没指向这个 run 目录。先设置：\n"
            f'  $env:DATABASE_URL="sqlite:///{db_path.as_posix()}"\n'
            f'  $env:CHROMA_PATH="{(run_dir / "chroma").as_posix()}"'
        )

    from app.db.models import KnowledgeBase
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store

    db = SessionLocal()
    try:
        kb = db.query(KnowledgeBase).first()
        if kb is None:
            raise SystemExit("✗ 这个库里没有知识库")
        kb_id = kb.id
    finally:
        db.close()

    relevance, _ = load_relevance(db_path)
    items = [json.loads(line) for line in
             (QUESTION_DIR / "test.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    targets = [i for i in items if i["type"] in CATEGORIES]
    missing = [i["qid"] for i in targets if i["qid"] not in relevance]

    store = get_vector_store()
    records = []
    for item in targets:
        rel = relevance.get(item["qid"])
        if not rel:
            continue
        hits = store.search(kb_id, item["question"], top_k=args.k)
        ranked = [h["id"] for h in hits]
        first = next((i + 1 for i, cid in enumerate(ranked) if cid in rel), None)
        records.append({
            "qid": item["qid"],
            "type": item["type"],
            "variant": item.get("variant"),
            "question": item["question"],
            "relevant": sorted(rel),
            "retrieved": ranked,
            "recall": 1.0 if first else 0.0,
            "mrr": (1.0 / first) if first else 0.0,
            "ndcg": round(ndcg_at_k(ranked, rel, args.k), 4),
        })

    def mean(values):
        return round(sum(values) / len(values), 4) if values else None

    summary = {
        "k": args.k,
        "targets_total": len(targets),
        "labeled": len(records),
        "label_coverage": round(len(records) / len(targets), 4) if targets else None,
        "unlabeled_qids": missing,
        "overall": {
            "recall": mean([r["recall"] for r in records]),
            "mrr": mean([r["mrr"] for r in records]),
            "ndcg": mean([r["ndcg"] for r in records]),
        },
        "by_type": {},
        "by_variant": {},
    }
    for cat in CATEGORIES:
        rows = [r for r in records if r["type"] == cat]
        summary["by_type"][cat] = {
            "n": len(rows),
            "recall": mean([r["recall"] for r in rows]),
            "ndcg": mean([r["ndcg"] for r in rows]),
        }
    for variant in sorted({r["variant"] for r in records if r["variant"]}):
        rows = [r for r in records if r["variant"] == variant]
        summary["by_variant"][variant] = {
            "n": len(rows), "recall": mean([r["recall"] for r in rows]),
            "ndcg": mean([r["ndcg"] for r in rows]),
        }

    payload = {
        "meta": {
            "day": 38,
            "run_dir": run_dir.relative_to(_ROOT).as_posix(),
            "group": args.group or run_dir.parent.name,
            "kb_id": kb_id,
            "db": db_path.as_posix(),
            "metric": f"Recall@{args.k} / MRR / NDCG@{args.k}",
            "note": (
                "相关集由题集 source_section 的小节编号自动匹配 chunks.header_path；"
                "只评 answerable + outdated"
                "（gap/no_answer 的正确答案是「库里没有」，Recall 无定义）"
            ),
        },
        "summary": summary,
        "records": records,
    }
    out = Path(args.out)
    out = out if out.is_absolute() else _ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[{payload['meta']['group']}] n={summary['labeled']}/{summary['targets_total']}"
          f"（覆盖 {summary['label_coverage']:.0%}）"
          f"｜Recall@{args.k}={summary['overall']['recall']:.3f}"
          f"｜MRR={summary['overall']['mrr']:.3f}"
          f"｜NDCG@{args.k}={summary['overall']['ndcg']:.3f}")
    for cat, s in summary["by_type"].items():
        print(f"    {cat:<11} n={s['n']:<3} recall={s['recall']} ndcg={s['ndcg']}")
    if missing:
        print(f"    ⚠ 未自动标注：{missing}")
    print(f"结果 → {out.relative_to(_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
