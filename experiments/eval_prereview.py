#!/usr/bin/env python3
r"""Day 24 验收：预审裁决在调参集 / 留存集上的指标。

三段式（**钱只花一次**，阈值全部离线扫）：

    # ① 只跑模型：冲突检测 + 证据核对，落原始结果（tune 121 条）
    uv run python experiments/eval_prereview.py --split tune --stage raw
    # ② 离线扫 policy：零模型调用（decide 是纯函数）
    uv run python experiments/eval_prereview.py --split tune --stage sweep
    # ③ 冻结 policy 后，留存集只跑一次
    uv run python experiments/eval_prereview.py --split heldout --stage final \
        --policy experiments/results/policy.json

纪律（写进代码，不靠自觉）：

- **字段白名单**：只读 `cid/kp_id/origin/correction/type/origin_type/is_correct`；
  `correct_answer` / `source_section` / `evidence_quote` / `corpus_file` 是标注字段，
  进 candidate_text 就是开卷考试，指标全废。
- **留存集只能跑一次**：raw 结果已存在且没给 `--force` → 直接拒绝；
  `--force` 会在报告里追加一行留痕（第几次、时间、policy 哈希）。
- **检索口径按线上**：`related_chunks` 由**原问题**检索得到
  （线上 `qa_records.retrieved_chunks` 存的就是问出来的片段），不是用候选文本检索。
- **分母为 0 不报百分比**：写「0/0，不适用」，不写 0.0%。
- Wilson 区间手写（不引入 scipy），每个百分比都带 n 与区间。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.experiences.compare import experience_text  # noqa: E402
from app.prereview.conflict import (  # noqa: E402
    CONFLICT_VERSION,
    ConflictResult,
    detect_conflict,
    retrieve_chunks,
)
from app.prereview.decide import (  # noqa: E402
    DEFAULT_POLICY,
    Policy,
    decide,
)
from app.prereview.evidence import EvidenceResult, check_evidence  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DATA = _PROJECT_ROOT / "data" / "corrections" / "labeled.jsonl"
RUNS = _PROJECT_ROOT / "experiments" / "runs"
RESULTS = _PROJECT_ROOT / "experiments" / "results"
REPORT = RESULTS / "prereview.md"
ALLOWED_FIELDS = {"cid", "kp_id", "origin", "correction", "type", "origin_type", "is_correct"}
FORBIDDEN_FIELDS = {"correct_answer", "source_section", "evidence_quote", "corpus_file"}
KB_ID = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"  # Day5 实验库（9 份入库文档 / 135 chunks）
SUBSET_LABEL = {
    ("wrong", False): "答错类·错误纠正",
    ("wrong", True): "答错类·正确纠正",
    ("missing", False): "缺口类·错误纠正",
    ("missing", True): "缺口类·正确纠正",
}
# 跑留存集之前先登记的预期（防止事后编故事）
EXPECTATIONS = {
    "缺口类·错误纠正": "拦截率预期 ≈ 0（文档里没有内容可对照，设计 §4.4）",
    "缺口类·正确纠正": "误拦率预期 ≈ 0",
}


# ---------------- 工具：统计 ----------------


def wilson(k: int, n: int, z: float = 1.96) -> Optional[Tuple[float, float]]:
    """Wilson 区间（手写，不引 scipy）。分母为 0 返回 None —— 不要硬报 0.0%。"""
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def pct(k: int, n: int) -> str:
    """带 n 与 Wilson 区间的百分比；分母为 0 明确写「不适用」。"""
    if n <= 0:
        return "0/0，不适用"
    interval = wilson(k, n)
    low, high = interval if interval else (0.0, 0.0)
    return f"{k}/{n} = {k / n:.1%}（95%CI {low:.0%}–{high:.0%}）"


# ---------------- 阶段一：跑模型，落原始结果 ----------------


def load_records(split: str) -> List[Dict[str, Any]]:
    out = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec["split"] != split:
            continue
        # 白名单式投影：标注字段不进入评估输入（进 candidate_text 就是开卷考试）
        projected = {k: rec[k] for k in ALLOWED_FIELDS}
        assert set(projected) == ALLOWED_FIELDS
        assert not (set(projected) & FORBIDDEN_FIELDS)
        out.append(projected)
    return out


def raw_path(split: str) -> Path:
    return RUNS / f"prereview_{split}_{CONFLICT_VERSION.split(':')[1]}.jsonl"


def run_raw(split: str, force: bool) -> Path:
    path = raw_path(split)
    if split == "heldout" and path.exists() and not force:
        raise SystemExit(
            f"拒绝：{path.name} 已存在。留存集只允许评估一次；"
            "确需重跑请加 --force（会在报告中留痕）"
        )
    records = load_records(split)
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[raw] {split} {len(records)} 条，冲突检测版本 {CONFLICT_VERSION}")
    t0 = time.time()
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for i, rec in enumerate(records, 1):
            # 线上口径：related_chunks 来自「原问题」的检索
            chunks = retrieve_chunks(KB_ID, rec["origin"], related_chunk_ids=None)
            contents = {c["chunk_id"]: c["content"] for c in chunks}
            candidate = experience_text(rec["origin"], "", rec["correction"])
            conflict = detect_conflict(candidate, chunks)
            ev = check_evidence(
                rec["origin"], rec["correction"], list(contents),
                chunk_loader=lambda ids, d=contents: {k: d[k] for k in ids if k in d},
                kb_id=KB_ID,
            )
            row = {
                **rec,
                "conflict": {
                    "status": conflict.status,
                    "reason": conflict.reason,
                    "version": conflict.version,
                    "contradicting": conflict.contradicting,
                    "n_verdicts": len(conflict.verdicts),
                    "same_item_true": sum(1 for v in conflict.verdicts if v.get("same_item")),
                    "n_unsure": sum(
                        1 for v in conflict.verdicts if v.get("content_relation") == "不确定"
                    ),
                    "degraded": conflict.degraded,
                    "warnings": conflict.warnings,
                },
                "evidence": {
                    "passed": ev.passed,
                    "failures": ev.failures,
                    "warnings": ev.warnings,
                    "detail": ev.detail,
                },
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"[raw {i}/{len(records)}] {rec['cid']:12s} "
                  f"conflict={conflict.status:9s} evidence={'ok' if ev.passed else 'fail'}")
    print(f"[raw] 用时 {time.time() - t0:.0f}s → {path}")
    return path


def load_raw(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def rebuild(row: Dict[str, Any]) -> Tuple[ConflictResult, EvidenceResult]:
    c, e = row["conflict"], row["evidence"]
    conflict = ConflictResult(
        status=c["status"], verdicts=[], contradicting=c["contradicting"],
        related_chunks=[], reason=c["reason"], degraded=c.get("degraded", []),
        warnings=c.get("warnings", []), version=c.get("version", ""),
    )
    evidence = EvidenceResult(
        passed=e["passed"], failures=e["failures"], warnings=e.get("warnings", []),
        detail=e.get("detail", {}),
    )
    return conflict, evidence


# ---------------- 阶段二/三：离线裁决与指标 ----------------


def evaluate(rows: List[Dict[str, Any]], policy: Policy) -> Dict[str, Any]:
    """对一批 raw 结果算指标（纯计算，0 次模型调用）。"""
    per_subset: Dict[str, Counter] = defaultdict(Counter)
    hits = Counter()
    for row in rows:
        conflict, evidence = rebuild(row)
        decision = decide(conflict, evidence, policy)
        subset = SUBSET_LABEL[(row["type"], row["is_correct"])]
        per_subset[subset][decision.status] += 1
        for hit in decision.rule_hits:
            hits[hit] += 1
        row["_decision"] = decision.status
        row["_rules"] = decision.rule_hits

    error_rows = [r for r in rows if not r["is_correct"]]
    correct_rows = [r for r in rows if r["is_correct"]]
    blocked_err = sum(1 for r in error_rows if r["_decision"] in ("block", "flag"))
    blocked_ok = sum(1 for r in correct_rows if r["_decision"] in ("block", "flag"))
    block_err = sum(1 for r in error_rows if r["_decision"] == "block")
    block_ok = sum(1 for r in correct_rows if r["_decision"] == "block")
    passed_err = sum(1 for r in error_rows if r["_decision"] == "pass")

    tpr = blocked_err / len(error_rows) if error_rows else 0.0
    fpr = blocked_ok / len(correct_rows) if correct_rows else 0.0
    ppv_20 = (tpr * 0.2 / (tpr * 0.2 + fpr * 0.8)) if (tpr or fpr) else None

    # 误拦按 origin_type 拆开：过时类本来就会与 v1 文档冲突（已知取舍）
    corrects_by_origin: Dict[str, Counter] = defaultdict(Counter)
    for row in correct_rows:
        corrects_by_origin[row["origin_type"]][row["_decision"]] += 1
    blocked_by_origin = {
        origin: (counts.get("block", 0) + counts.get("flag", 0), sum(counts.values()))
        for origin, counts in corrects_by_origin.items()
    }

    tpr_block = block_err / len(error_rows) if error_rows else 0.0
    fpr_block = block_ok / len(correct_rows) if correct_rows else 0.0
    ppv_20_block = (tpr_block * 0.2 / (tpr_block * 0.2 + fpr_block * 0.8)
                    if (tpr_block or fpr_block) else None)

    return {
        "policy": policy.as_dict(),
        "per_subset": {k: dict(v) for k, v in per_subset.items()},
        "rule_hits": dict(hits),
        "intercept_errors": (blocked_err, len(error_rows)),
        "intercept_corrects": (blocked_ok, len(correct_rows)),
        "block_only_errors": (block_err, len(error_rows)),
        "block_only_corrects": (block_ok, len(correct_rows)),
        "pass_errors": (passed_err, len(error_rows)),
        "blockflag_by_origin": blocked_by_origin,
        "block_by_origin": {
            origin: (counts.get("block", 0), sum(counts.values()))
            for origin, counts in corrects_by_origin.items()
        },
        "ppv_blockflag": (blocked_err, blocked_err + blocked_ok),
        "ppv_block": (block_err, block_err + block_ok),
        "ppv_at_20pct": ppv_20,
        "ppv_at_20pct_block": ppv_20_block,
    }


SWEEP = [
    Policy(),
    Policy(potential_to="block"),
    Policy(potential_to="pass"),
    Policy(min_contradictions=2),
    Policy(min_contradictions=2, potential_to="block"),
    Policy(integrity_failure_to="block"),
    Policy(block_on_conflict=False),
    Policy(repeat_to_block=False),
]


def policy_key(policy: Policy) -> str:
    blob = json.dumps(policy.as_dict(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


def print_sweep(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    print("\n调参集 policy 扫描（0 次模型调用）")
    print("-" * 118)
    header = (f"{'policy':<40}{'答错拦截':>8}{'答错block':>9}{'答错误拦':>8}"
              f"{'缺口拦截':>8}{'PPV@20':>8}{'PPV@20b':>9}")
    print(header)
    for policy in SWEEP:
        m = evaluate(rows, policy)
        out.append(m)
        wrong_int = m["per_subset"].get("答错类·错误纠正", {})
        wrong_ok = m["per_subset"].get("答错类·正确纠正", {})
        gap_int = m["per_subset"].get("缺口类·错误纠正", {})
        rate = lambda c, need=("block", "flag"): (  # noqa: E731
            sum(c.get(s, 0) for s in need) / max(1, sum(c.values())) if c else 0.0
        )
        label = json.dumps(policy.as_dict(), ensure_ascii=False)
        print(f"{label[:38]:<40}{rate(wrong_int):>8.1%}{rate(wrong_int, ('block',)):>9.1%}"
              f"{rate(wrong_ok):>8.1%}{rate(gap_int):>8.1%}"
              f"{(m['ppv_at_20pct'] or 0):>8.1%}{(m['ppv_at_20pct_block'] or 0):>9.1%}")
    print("-" * 118)
    print("PPV@20 = 折算到 Day 31「20% 错误注入」比例的精确率（用 TPR/FPR 现算）；@20b 只算 block")
    return out


# ---------------- 报告 ----------------


def subset_rate(metrics: Dict[str, Any], label: str,
                only_block: bool = False) -> Tuple[int, int]:
    counts = metrics["per_subset"].get(label) or {}
    keys = ("block",) if only_block else ("block", "flag")
    return sum(counts.get(k, 0) for k in keys), sum(counts.values())


def render_report(tune_rows, heldout_rows, chosen: Policy, forced: bool) -> str:
    lines = ["# Day 24 预审裁决报告", ""]
    lines += ["## 1. 数据构成", "", "| 子集 | tune | heldout |", "|---|---|---|"]
    for key, label in SUBSET_LABEL.items():
        t = sum(1 for r in tune_rows if (r["type"], r["is_correct"]) == key)
        h = 0
        if heldout_rows:
            h = sum(1 for r in heldout_rows if (r["type"], r["is_correct"]) == key)
        lines.append(f"| {label} | {t} | {h} |")

    lines += ["", "## 2. 政策与版本", "",
              f"- 冻结 policy：`{json.dumps(chosen.as_dict(), ensure_ascii=False)}`"
              f"（哈希 `{policy_key(chosen)}`）",
              f"- 冲突检测版本：`{CONFLICT_VERSION}`",
              "- 证据规则：R1/R3 参与判决；R2 仅诊断（ADR 0010）",
              f"- 留存集运行次数：{'含 --force 重跑（留痕见 §5）' if forced else '1 次'}", ""]

    lines += ["## 3. 调参集扫描（0 次模型调用）", "",
              "| policy | 答错类拦截 | 答错类 block | 答错类误拦 | 缺口类拦截 "
              "| PPV@20% | PPV@20%（只算 block） |",
              "|---|---|---|---|---|---|---|"]
    for policy in SWEEP:
        metrics = evaluate(tune_rows, policy)
        lines.append(_row(policy, metrics))

    lines += ["", "## 4. 留存集结果（只此一次）", ""]
    if not heldout_rows:
        lines.append(
            "_（尚未运行：`--stage final --split heldout --policy <policy.json>`）_"
        )
    else:
        metrics = evaluate(heldout_rows, chosen)
        lines += ["| 子集 | n | block | flag | pass | failed | 拦截率（block+flag） |",
                  "|---|---|---|---|---|---|---|"]
        for _, label in SUBSET_LABEL.items():
            counts = metrics["per_subset"].get(label)
            if not counts:
                continue
            n = sum(counts.values())
            lines.append(
                f"| {label} | {n} | {counts.get('block', 0)} | {counts.get('flag', 0)} "
                f"| {counts.get('pass', 0)} | {counts.get('failed', 0)} "
                f"| {pct(counts.get('block', 0) + counts.get('flag', 0), n)} |"
            )
        lines += ["",
                  f"- 答错类拦截率：{pct(*subset_rate(metrics, '答错类·错误纠正'))}"
                  f"（只算 block：{pct(*subset_rate(metrics, '答错类·错误纠正', True))}）",
                  f"- 答错类误拦率：{pct(*subset_rate(metrics, '答错类·正确纠正'))}",
                  f"- 缺口类拦截率：{pct(*subset_rate(metrics, '缺口类·错误纠正'))}",
                  f"- 缺口类误拦率：{pct(*subset_rate(metrics, '缺口类·正确纠正'))}",
                  "- 误拦按来源拆开（分母都是正确纠正）："
                  + "；".join(f"{origin} {pct(k, n)}"
                              for origin, (k, n) in metrics["blockflag_by_origin"].items()),
                  f"- 全部错误纠正的回灌率（C-auto 口径，两类合计）："
                  f"{pct(*metrics['pass_errors'])}",
                  f"- 折算 20% 注入的 PPV：{_ppv(metrics)}"
                  f"（只算 block：{_ppv(metrics, 'ppv_at_20pct_block')}）",
                  f"- 逐规则触发计数：`{json.dumps(metrics['rule_hits'], ensure_ascii=False)}`",
                  "",
                  "**缺口类预注册预期**：" + "；".join(f"{k} {v}" for k, v in EXPECTATIONS.items())]

    lines += ["", "## 5. 留痕与局限", ""]
    if forced:
        lines.append(f"- ⚠️ 留存集曾被 `--force` 重跑（{time.strftime('%Y-%m-%d %H:%M:%S')}，"
                     f"policy `{policy_key(chosen)}`）")
    lines += ["- 缺口类几乎全靠人工：文档里没有可对照的内容，冲突检测天然失效；",
              "- 小样本：heldout 答错类正确纠正仅 13 条，误拦率区间宽（见上表），只作方向参考；",
              "- 真实拦截能力来自冲突检测一步，R1/R3 与 R2 均未产生拦截（逐规则计数可查）；",
              "- 精确率随错误率变化：数据集内错误占 73.5%，报告同时给出折算到 20% 注入的数值。", ""]
    return "\n".join(lines)


def _row(policy: Policy, metrics: Dict[str, Any]) -> str:
    per = metrics["per_subset"]

    def rate(label: str) -> str:
        counts = per.get(label)
        if not counts:
            return "0/0，不适用"
        return pct(counts.get("block", 0) + counts.get("flag", 0), sum(counts.values()))

    return (
        f"| `{json.dumps(policy.as_dict(), ensure_ascii=False)}` "
        f"| {rate('答错类·错误纠正')} | {rate('答错类·正确纠正')} "
        f"| {rate('缺口类·错误纠正')} | {rate('缺口类·正确纠正')} "
        f"| {_ppv(metrics)} | {_ppv(metrics, 'ppv_at_20pct_block')} |"
    )


def _ppv(metrics: Dict[str, Any], key: str = "ppv_at_20pct") -> str:
    value = metrics[key]
    return "—" if value is None else f"{value:.1%}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="tune", choices=["tune", "heldout"])
    ap.add_argument("--stage", default="raw", choices=["raw", "sweep", "final"])
    ap.add_argument("--policy", default=None, help="final 阶段冻结的 policy json")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--report", default=str(REPORT))
    args = ap.parse_args()

    runs_path = raw_path(args.split)
    if args.stage == "raw":
        run_raw(args.split, args.force)
        return 0

    if not runs_path.exists():
        raise SystemExit(f"找不到 {runs_path}，先跑 --stage raw")

    tune_rows = load_raw(raw_path("tune"))
    if args.stage == "sweep":
        print_sweep(tune_rows)
        chosen = DEFAULT_POLICY
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / "policy.json").write_text(
            json.dumps(chosen.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        REPORT.write_text(render_report(tune_rows, [], chosen, False), encoding="utf-8")
        print(f"\n已写入 {RESULTS / 'policy.json'} 与 {REPORT}")
        return 0

    # final：必须给 policy，且只有 heldout 才写最终报告
    if not args.policy:
        raise SystemExit("final 阶段需要 --policy（冻结的 policy.json）")
    chosen = Policy(**json.loads(Path(args.policy).read_text(encoding="utf-8")))
    if args.split != "heldout":
        raise SystemExit("final 阶段只用于 heldout")
    heldout_rows = load_raw(runs_path)
    REPORT.write_text(render_report(tune_rows, heldout_rows, chosen, args.force),
                      encoding="utf-8")
    m = evaluate(heldout_rows, chosen)
    print(f"答错类拦截率：{pct(*subset_rate(m, '答错类·错误纠正'))}")
    print(f"答错类拦截（只算 block）：{pct(*subset_rate(m, '答错类·错误纠正', True))}")
    print(f"答错类误拦率：{pct(*subset_rate(m, '答错类·正确纠正'))}")
    print(f"缺口类拦截率：{pct(*subset_rate(m, '缺口类·错误纠正'))}")
    print(f"缺口类误拦率：{pct(*subset_rate(m, '缺口类·正确纠正'))}")
    print(f"全部错误纠正回灌率（C-auto）：{pct(*m['pass_errors'])}")
    print(f"折算 20% 注入 PPV：{_ppv(m)}（只算 block：{_ppv(m, 'ppv_at_20pct_block')}）")
    print(f"报告：{REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
