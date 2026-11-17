#!/usr/bin/env python3
"""Day 12：调缺口去重（τ_low 扫描 + LLM 判重端到端 F1 + 顺序稳定性）

读 data/questions/dedup_pairs.jsonl（40 对：20 同义 + 20 相近但不同）：
- 扫 τ_low（0.40–0.70）：选「同义对召回 ≥95%」条件下的最大 τ_low
- 端到端 F1 基于**全部 40 对**：<τ_low 的 same 对算粗筛漏掉（FN），different 对算粗筛正确排除（TN）
- 对 ≥τ_low 的对用 LLM 判重，(A,B) 与 (B,A) 各跑一次，报顺序不一致率
- 关掉 LLM 缓存：测的是真实判重，不是缓存命中的假稳定（Claude Day 12 意见 1）

用法: uv run python experiments/tune_dedup.py
"""

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 必须在创建 LLM 之前（测真实判重）

from app.gaps.cluster import cosine_similarity, judge_same_question  # noqa: E402
from app.llm.client import get_embeddings, get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

PAIRS = _PROJECT_ROOT / "data" / "questions" / "dedup_pairs.jsonl"


def load_pairs() -> list[dict]:
    lines = PAIRS.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def main() -> int:
    pairs = load_pairs()
    print(f"载入 {len(pairs)} 对标注问题对\n")

    embeddings = get_embeddings()
    texts = [p["a"] for p in pairs] + [p["b"] for p in pairs]
    vecs = embeddings.embed_documents(texts)
    vec = dict(zip(texts, vecs))

    sims = {p["id"]: cosine_similarity(vec[p["a"]], vec[p["b"]]) for p in pairs}
    same_sims = [s for p in pairs if p["label"] == "same" for s in [sims[p["id"]]]]
    diff_sims = [s for p in pairs if p["label"] == "different" for s in [sims[p["id"]]]]
    print(f"同义对相似度范围：{min(same_sims):.3f} – {max(same_sims):.3f}")
    print(f"相近不同对相似度范围：{min(diff_sims):.3f} – {max(diff_sims):.3f}\n")

    # 扫 τ_low
    print("τ_low 扫描（同义召回 = same 对相似度 ≥ τ 的比例）：")
    print(f"{'τ':>6} {'同义召回':>10} {'different通过粗筛':>18}")
    best_tau = None
    for tau in [round(0.40 + 0.05 * i, 2) for i in range(7)]:
        recall = sum(1 for s in same_sims if s >= tau) / len(same_sims)
        diff_pass = sum(1 for s in diff_sims if s >= tau) / len(diff_sims)
        mark = ""
        if recall >= 0.95:
            best_tau = tau
            mark = "  ← 可选"
        print(f"{tau:>6.2f} {recall:>10.2%} {diff_pass:>18.2%}{mark}")

    if best_tau is None:
        print("\n✗ 没有任何 τ_low 满足同义召回 ≥95%")
        return 1
    tau = best_tau
    print(f"\n选定 τ_low = {tau}（同义召回 ≥95% 的最大值）")

    # 端到端：基于全部 40 对
    llm = get_llm()
    tp = fp = fn = tn = 0
    flips = 0
    n_llm_pairs = 0
    for p in pairs:
        s = sims[p["id"]]
        if s < tau:
            # 粗筛直接排除，不调 LLM
            if p["label"] == "same":
                fn += 1  # 粗筛漏掉同义对
            else:
                tn += 1  # 粗筛正确排除
            continue
        n_llm_pairs += 1
        ab = judge_same_question(p["a"], p["b"], llm).same
        ba = judge_same_question(p["b"], p["a"], llm).same
        if ab != ba:
            flips += 1
        if p["label"] == "same":
            if ab:
                tp += 1
            else:
                fn += 1
        else:
            if ab:
                fp += 1
            else:
                tn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    print(f"\n端到端（基于全部 {len(pairs)} 对，τ_low={tau}）：")
    print(f"  TP={tp} FP={fp} FN={fn} TN={tn}")
    print(f"  precision={precision:.3f}  recall={recall:.3f}  F1={f1:.3f}")
    print(f"  粗筛漏掉的同义对（FN 里的粗筛漏）= "
          f"{sum(1 for p in pairs if p['label'] == 'same' and sims[p['id']] < tau)}")
    print(f"  顺序不一致（(A,B)≠(B,A)）：{flips}/{n_llm_pairs}")
    print(f"  LLM 调用：判重 {n_llm_pairs} 对 × 2 方向 = {n_llm_pairs * 2} 次")
    print("  （线上每个新缺口判重 ≤ k=3 次；本脚本 ×2 是把稳定性测试也算进去）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
