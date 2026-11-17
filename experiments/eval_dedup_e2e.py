#!/usr/bin/env python3
"""Day 12 端到端去重评测：20 问题按到达顺序真跑图 1，对比 gold 簇划分。

- 用 pairwise precision/recall（不是逐对准确率），衡量的是「聚类结果」而非「单对判断」
- 跑正序 + 逆序两种到达顺序，看是否稳定（Claude Day 12 意见 5）
- 独立临时库 + 关 LLM 缓存，测真实判重

用法: uv run python experiments/eval_dedup_e2e.py
"""

import json
import os
import sys
import tempfile
import uuid
from itertools import combinations
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="evokb-e2e-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'e2e.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 测真实判重，不碰缓存

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Base, KnowledgeGap  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.gaps.detect import normalize_question  # noqa: E402
from app.graphs.gap_graph import run_gap_graph  # noqa: E402
from app.llm.client import get_embeddings, get_llm  # noqa: E402

CLUSTERS = _PROJECT_ROOT / "data" / "questions" / "dedup_clusters.jsonl"


def load_items() -> list[dict]:
    lines = CLUSTERS.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def pairwise_metrics(items: list[dict], assignment: dict) -> tuple:
    """对比 gold 簇与预测簇，算 pairwise precision/recall/F1。"""
    tp = fp = fn = tn = 0
    for x, y in combinations(items, 2):
        gold_same = x["cluster"] == y["cluster"]
        actual_same = assignment[x["question"]] == assignment[y["question"]]
        if gold_same and actual_same:
            tp += 1
        elif gold_same and not actual_same:
            fn += 1
        elif not gold_same and actual_same:
            fp += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return tp, fp, fn, tn, precision, recall, f1


def run_order(items: list[dict], kb_id: str, embeddings, llm) -> dict:
    """按到达顺序真跑图 1，返回 {原始question: 实际cluster_id}。"""
    for item in items:
        run_gap_graph(
            qa_record_id=str(uuid.uuid4()),
            kb_id=kb_id,
            question=item["question"],
            answer_status="none",
            embeddings=embeddings,
            llm=llm,
        )

    db = SessionLocal()
    try:
        rows = db.query(KnowledgeGap).filter(KnowledgeGap.kb_id == kb_id).all()
        by_norm_q = {r.question: r.cluster_id for r in rows}
    finally:
        db.close()

    return {item["question"]: by_norm_q.get(normalize_question(item["question"]))
            for item in items}


def main() -> int:
    items = load_items()
    gold_clusters = {i["cluster"] for i in items}
    print(f"载入 {len(items)} 个问题，gold {len(gold_clusters)} 个簇")
    print(f"独立临时库：{_TMP}")

    Base.metadata.create_all(engine)
    embeddings = get_embeddings()
    llm = get_llm()

    for name, order in [("正序", items), ("逆序", list(reversed(items)))]:
        kb_id = str(uuid.uuid4())  # 两种顺序各用独立 kb_id，互不干扰
        assignment = run_order(order, kb_id, embeddings, llm)
        tp, fp, fn, tn, precision, recall, f1 = pairwise_metrics(items, assignment)
        n_clusters = len({c for c in assignment.values() if c})
        print(f"\n[{name}] 实际簇数={n_clusters}（gold={len(gold_clusters)}）")
        print(f"  pairwise: TP={tp} FP={fp} FN={fn} TN={tn}")
        print(f"  precision={precision:.3f}  recall={recall:.3f}  F1={f1:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
