#!/usr/bin/env python3
"""Day 34：从结果文件重算报告要用的全部数字（单一事实来源）。

报告里**每一个数字**都必须能在这里重算出来，且 `tests/test_report_data.py` 会断言
`experiments/results/report_data.json` 与「现在重算一遍」完全一致——手抄进 report.md 的数字
一旦过期，测试立刻红。

用法：
    uv run python experiments/report_data.py            # 重算并写 report_data.json
    uv run python experiments/report_data.py --print    # 只打印不写
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402
from experiments.judging import wilson  # noqa: E402

RESULTS = _ROOT / "experiments" / "results"
OUT = RESULTS / "report_data.json"

GROUPS = ("A", "B", "C", "C-auto", "D")
SEEDS = {
    "A": (42, 43, 44),
    "B": (42, 43, 44),
    "C": (42,),
    "C-auto": (42, 43, 44),
    "D": (42, 43, 44),
}
CATEGORIES = ("answerable", "gap", "outdated", "no_answer")

# Day 24 已冻结的留存集结果（只跑过一次）。数字来自
# `experiments/results/prereview.md` §3.2，原始记录
# `experiments/runs/prereview_heldout_b44d9fb4.jsonl`（83 条）。
# 这里只抄汇总，不重跑模型——重跑就等于第二次看留存集，违反 §9.7 的划分。
PREREVIEW_HELDOUT = {
    "source": "experiments/results/prereview.md §3.2 / runs/prereview_heldout_b44d9fb4.jsonl",
    "samples": 83,
    "wrong_error": {"n": 39, "block": 36, "flag": 0, "pass": 3,
                    "rate": 0.9231, "ci95": [0.80, 0.97]},
    "wrong_correct": {"n": 13, "block": 3, "flag": 0, "pass": 10,
                      "rate": 0.2308, "ci95": [0.08, 0.50]},
    "missing_error": {"n": 22, "block": 0, "flag": 0, "pass": 22,
                      "rate": 0.0, "ci95": None},
    "missing_correct": {"n": 9, "block": 0, "flag": 0, "pass": 9,
                        "rate": 0.0, "ci95": None},
    "ppv_at_20pct": 0.520,
    "wrong_reinject": {"n": 61, "injected": 25, "rate": 0.4098, "ci95": [0.30, 0.54]},
    "misblock_split": {"answerable": "0/10", "outdated": "3/3", "gap": "0/9"},
}


def _read(path: Path) -> Optional[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _mean(values: List[float]) -> Optional[float]:
    return round(statistics.fmean(values), 4) if values else None


def _ratio(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den else None


def run_stats(group: str, seed: int) -> Optional[dict]:
    """单次实验（run + eval_test）的指标。"""
    run = _read(RESULTS / f"exp_{group}_s{seed}_run.json")
    ev = _read(RESULTS / f"exp_{group}_s{seed}_eval_test.json")
    if run is None or ev is None:
        return None
    s = ev["summary"]
    inj = run.get("injection") or {}
    corr = (run.get("learning") or {}).get("corrections") or []
    pre: Dict[str, int] = {}
    for c in corr:
        key = c.get("pre_review_status") or "none"
        pre[key] = pre.get(key, 0) + 1
    rounds = (run.get("learning") or {}).get("rounds") or []
    return {
        "group": group,
        "seed": seed,
        "questions": len(rounds),
        "answerable_acc": s["answerable"]["accuracy"],
        "gap_correct": s["coverage_gap"]["answered_correctly"],
        "gap_total": s["coverage_gap"]["total"],
        "coverage": s["coverage_gap"]["rate"],
        "outdated_acc": s["outdated"]["accuracy"],
        "no_answer_acc": s["no_answer"]["accuracy"],
        "overall_acc": s["overall"]["accuracy"],
        "same_kp_acc": (ev.get("by_variant") or {}).get("same_kp", {}).get("accuracy"),
        "new_kp_acc": (ev.get("by_variant") or {}).get("new_kp", {}).get("accuracy"),
        "outcome": s["gap"].get("outcome"),
        "corrections": len(corr),
        "wrong_corrections": sum(1 for c in corr if not c["is_correct"]),
        "pre_review": pre,
        "candidates_left": inj.get("candidates_left"),
        "verified_wrong": inj.get("verified_wrong"),
        "wrong_injected": inj.get("wrong_injected"),
        "llm_calls": (run.get("usage") or {}).get("total", {}).get("llm_calls"),
        "cumulative_gaps": _cumulative_gaps(rounds),
    }


def _cumulative_gaps(rounds: List[dict]) -> List[int]:
    """每轮结束时累计发现的缺口数（图 4 用真实数据，不编曲线）。"""
    out, total = [], 0
    for r in rounds:
        total += 1 if r.get("is_gap") else 0
        out.append(total)
    return out


def ablation_stats() -> Optional[dict]:
    """预审消融（Day 39 离线重算，0 次 LLM）：三变体的拦截/误拦率。"""
    payload = _read(RESULTS / "prereview_ablation.json")
    if not payload:
        return None
    return {
        "reproduced_day24": payload["meta"]["reproduced_day24"],
        "samples": payload["meta"]["samples"],
        "variants": payload["summary"],
    }


def weight_sweep_stats() -> dict:
    """经验权重扇（Day 39）：只测检索端，因为权重只影响经验与文档的排序融合。"""
    out: Dict[str, dict] = {}
    for group in ("C-auto", "D"):
        for weight in ("1.0", "1.2", "1.5"):
            payload = _read(RESULTS / f"retrieval_{group}_w{weight}.json")
            if not payload:
                continue
            s = payload["summary"]["overall"]
            out.setdefault(group, {})[weight] = {
                "recall": s["recall"], "mrr": s["mrr"], "ndcg": s["ndcg"],
                "outdated_recall": payload["summary"]["by_type"]["outdated"]["recall"],
            }
    return out


def judge_audit_stats() -> Optional[dict]:
    """判分器校验（Day 39）：一致率/κ 与口径敏感性。必须带 labels_source。"""
    audit = _read(RESULTS / "judge_audit_result.json")
    rules = _read(RESULTS / "judge_rule_sensitivity.json")
    if not audit:
        return None
    return {
        "n": audit["n_scored"],
        "labels_source": audit["labels_source"],
        "agreement": audit["agreement"],
        "kappa": audit["kappa"],
        "by_type": {k: v["agreement"] for k, v in audit["by_type"].items()},
        "disagreements": [d["n"] for d in audit.get("disagreements", [])],
        "rule_sensitivity": None if not rules else {
            "judge_v2_version": rules["judge_v2_version"],
            "agreement": rules["agreement"],
            "kappa": rules["kappa"],
            "flips": len(rules["flips"]),
            "flip_types": rules["flip_types"],
        },
    }


def adversarial_stats() -> Optional[dict]:
    """对抗性纠正（Day 39）：三类样本的数值。——不把「无证据可对」当成「证据核对有效」"""
    payload = _read(RESULTS / "adversarial_d39.json")
    if not payload:
        return None
    return {
        "cases": payload["meta"]["cases"],
        "summary": payload["summary"],
    }


def retrieval_stats(group: str) -> Optional[dict]:
    """检索指标（Day 38，seed=42，各 run 目录独立跑）。仅 answerable + outdated。"""
    payload = _read(RESULTS / f"retrieval_{group}_s42.json")
    if not payload:
        return None
    s = payload["summary"]
    return {
        "k": s["k"],
        "labeled": s["labeled"],
        "targets": s["targets_total"],
        "coverage": s["label_coverage"],
        "recall": s["overall"]["recall"],
        "mrr": s["overall"]["mrr"],
        "ndcg": s["overall"]["ndcg"],
        "by_type": {cat: s["by_type"][cat] for cat in s["by_type"]},
    }


def build() -> dict:
    runs = {g: [r for seed in SEEDS[g] if (r := run_stats(g, seed))] for g in GROUPS}

    summary: Dict[str, dict] = {}
    for group, rows in runs.items():
        cov_n = sum(r["gap_total"] for r in rows)
        cov_k = sum(r["gap_correct"] for r in rows)
        lo, hi = wilson(cov_k, cov_n)
        summary[group] = {
            "runs": len(rows),
            "answerable_acc": {
                "mean": _mean([r["answerable_acc"] for r in rows]),
                "min": min(r["answerable_acc"] for r in rows),
                "max": max(r["answerable_acc"] for r in rows),
                "values": [r["answerable_acc"] for r in rows],
            },
            "coverage": {
                "mean": _mean([r["coverage"] for r in rows]),
                "min": min(r["coverage"] for r in rows),
                "max": max(r["coverage"] for r in rows),
                "values": [r["coverage"] for r in rows],
                "pooled": _ratio(cov_k, cov_n),
                "pooled_ci95": [round(lo, 4), round(hi, 4)],
                "correct": cov_k,
                "total": cov_n,
            },
            "outdated_acc": _mean([r["outdated_acc"] for r in rows]),
            "no_answer_acc": _mean([r["no_answer_acc"] for r in rows]),
            "overall_acc": _mean([r["overall_acc"] for r in rows]),
            "same_kp_acc": _mean([r["same_kp_acc"] for r in rows if r["same_kp_acc"] is not None]),
            "new_kp_acc": _mean([r["new_kp_acc"] for r in rows if r["new_kp_acc"] is not None]),
            "corrections": _mean([r["corrections"] for r in rows]),
            "wrong_corrections": _mean([r["wrong_corrections"] for r in rows]),
            "wrong_injected": _mean(
                [r["wrong_injected"] for r in rows if r["wrong_injected"] is not None]
            ),
            "wrong_injected_values": [r["wrong_injected"] for r in rows],
            "candidates_left": _mean([r["candidates_left"] for r in rows
                                      if r["candidates_left"] is not None]),
            "llm_calls": sum(r["llm_calls"] or 0 for r in rows),
        }

    # 人工审核量减少率：C 组被自动 block 的比例（不需要人工判断即可拦下的比例）
    c_rows = runs["C"]
    c_total = sum(r["corrections"] for r in c_rows)
    c_block = sum((r["pre_review"] or {}).get("block", 0) for r in c_rows)
    c_pass = sum((r["pre_review"] or {}).get("pass", 0) for r in c_rows)
    c_flag = sum((r["pre_review"] or {}).get("flag", 0) for r in c_rows)
    review_reduction = {
        "group": "C",
        "candidates": c_total,
        "block": c_block,
        "flag": c_flag,
        "pass": c_pass,
        "block_rate": _ratio(c_block, c_total),
        "block_rate_ci95": [round(v, 4) for v in wilson(c_block, c_total)],
        "note": (
            "block = 自动预审直接拦下、无需人工判断；"
            "pass = 仍需人工核对（缺口类预审几乎全 pass）"
        ),
    }

    faith = _read(RESULTS / "faithfulness_d33.json")
    faithfulness = {}
    if faith:
        for group, entry in faith["summary"].items():
            faithfulness[group] = {
                "n": entry["scored"],
                "mean": entry["all"]["mean"],
                "median": entry["all"]["median"],
                "min": entry["all"]["min"],
                "max": entry["all"]["max"],
                "by_type": {c: entry["by_type"][c]["mean"] for c in CATEGORIES},
            }

    return {
        "meta": {
            "day": 34,
            "groups": list(GROUPS),
            "seeds": {g: list(SEEDS[g]) for g in GROUPS},
            "test_questions": 40,
            "learn_questions": 40,
            "judge": "judge-v2:0534c7ed（gap 允许拒答或与标准答案一致，ADR 0013）",
            "sources": [
                "experiments/results/exp_<组>_s<seed>_run.json",
                "experiments/results/exp_<组>_s<seed>_eval_test.json",
                "experiments/results/faithfulness_d33.json",
                "experiments/results/prereview.md（Day 24 留存集）",
            ],
        },
        "runs": runs,
        "summary": summary,
        "review_reduction": review_reduction,
        "prereview_heldout": PREREVIEW_HELDOUT,
        "faithfulness": faithfulness,
        "retrieval": {g: r for g in GROUPS if (r := retrieval_stats(g))},
        "prereview_ablation": ablation_stats(),
        "retrieval_weight_sweep": weight_sweep_stats(),
        "judge_audit": judge_audit_stats(),
        "adversarial": adversarial_stats(),
    }


def print_table(data: dict) -> None:
    print(f"{'组':<8}{'可答':>8}{'覆盖':>8}{'过时':>8}{'无答案':>8}{'错误回灌(条)':>13}{'调用':>8}")
    for group in GROUPS:
        s = data["summary"][group]

        def pct(v):
            return "—" if v is None else f"{v:.1%}"

        bad = s["wrong_injected"]
        print(f"{group:<8}{pct(s['answerable_acc']['mean']):>8}"
              f"{pct(s['coverage']['pooled']):>8}{pct(s['outdated_acc']):>8}"
              f"{pct(s['no_answer_acc']):>8}"
              f"{('—' if bad is None else f'{bad:.1f}'):>13}"
              f"{s['llm_calls']:>8}")
    r = data["review_reduction"]
    print(f"\nC 组预审分布：block {r['block']} / flag {r['flag']} / pass {r['pass']}"
          f"（共 {r['candidates']} 条）→ 人工审核量减少率 {r['block_rate']:.1%}"
          f"（95%CI {r['block_rate_ci95'][0]:.0%}–{r['block_rate_ci95'][1]:.0%}）")

    if data.get("retrieval"):
        print(f"\n{'组':<8}{'Recall@k':>10}{'MRR':>8}{'NDCG@k':>9}{'标注覆盖':>9}")
        for group, ret in data["retrieval"].items():
            print(f"{group:<8}{ret['recall']:>10.3f}{ret['mrr']:>8.3f}"
                  f"{ret['ndcg']:>9.3f}{ret['coverage']:>9.0%}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Day 34 报告数据重算")
    ap.add_argument("--print", action="store_true", dest="print_only")
    args = ap.parse_args(argv)
    data = build()
    print_table(data)
    if not args.print_only:
        OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {OUT.relative_to(_ROOT)}")
    return 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
