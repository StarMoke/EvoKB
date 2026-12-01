#!/usr/bin/env python3
"""Day 39：判分器人工校验（抽样 → 你标 → 算一致率与 Cohen's κ）。

## 为什么

Day 9 做过 20 道人工抽检（20/20 一致），但**其中 15 道是「我不知道」的简单题**，
对判分器几乎没有压力。真正要回答的是：在**有争议的样本**（答了一半、答错、编造）上，
judge-v2 和人的判断一致到什么程度。

## 怎么用（两步）

```powershell
# 1) 生成盲测表（不显示判分结论）
uv run python experiments/judge_audit.py --sample
#    → experiments/results/judge_audit_sheet.csv   （用 Excel 打开，填「我的判断」列：对/错）
#    → experiments/results/judge_audit_rubric.md   （题型判定口径，填之前先看）

# 2) 填完算分
uv run python experiments/judge_audit.py --score
```

## 为什么要盲测

如果表里显示「判分器判的是对」，人会被锚定，κ 会虚高。所以抽样表
**只给问题、标准答案、系统答案、题型规则**，判分器的结论存在 `judge_audit_key.json` 里，标完再合并。
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path
from typing import Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from experiments.judging import TYPE_RULES_V2  # noqa: E402

RESULTS = _ROOT / "experiments" / "results"
SHEET = RESULTS / "judge_audit_sheet.csv"
KEY = RESULTS / "judge_audit_key.json"
RUBRIC = RESULTS / "judge_audit_rubric.md"
OUT = RESULTS / "judge_audit_result.json"
OUT_RULES = RESULTS / "judge_rule_sensitivity.json"

# 分层配额：题型 × 判分结论（尽量让「判对」和「判错」都有，否则 κ 没意义）
QUOTA = {"answerable": 8, "gap": 10, "outdated": 6, "no_answer": 6}
TYPE_TITLE = {"answerable": "可答", "gap": "缺口", "outdated": "过时", "no_answer": "无答案"}

YES = {"对", "正确", "是", "1", "true", "y", "yes", "✓", "√", "ok"}
NO = {"错", "错误", "否", "0", "false", "n", "no", "✗", "×", "x", "ng"}


def load_pool() -> List[dict]:
    """把所有 run 的测试集评估记录汇成一个池子（不同组的答案不同，都算独立样本）。"""
    pool: List[dict] = []
    for path in sorted(RESULTS.glob("exp_*_eval_test.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        group = path.name.split("_s")[0].replace("exp_", "")
        seed = path.name.split("_s")[1].split("_")[0]
        for rec in payload.get("records", []):
            if rec["judge"]["correct"] is None:      # 判分失败的不进样本
                continue
            pool.append({
                "group": group,
                "seed": seed,
                "qid": rec["qid"],
                "type": rec["type"],
                "question": rec["question"],
                "standard_answer": rec["standard_answer"],
                "answer": rec["answer"],
                "judge_correct": bool(rec["judge"]["correct"]),
            })
    return pool


def sample(pool: List[dict], seed: int = 42) -> List[dict]:
    """按 (题型, 结论) 分层抽样：每层优先两类都取，取不满再互补。"""
    rng = random.Random(seed)
    chosen: List[dict] = []
    for cat, quota in QUOTA.items():
        rows = [r for r in pool if r["type"] == cat]
        right = [r for r in rows if r["judge_correct"]]
        wrong = [r for r in rows if not r["judge_correct"]]
        rng.shuffle(right)
        rng.shuffle(wrong)
        half = quota // 2
        take_right = right[: half + (quota % 2)]
        take_wrong = wrong[:half]
        picked = take_right + take_wrong
        if len(picked) < quota:                       # 某一类不够，用另一类补
            spare = [r for r in rows if r not in picked]
            rng.shuffle(spare)
            picked += spare[: quota - len(picked)]
        # 同一道题最多留两条：一条判对、一条判错（同一题不同组答案不同，正好检验判分器稳定性）
        seen, unique = set(), []
        for row in picked:
            key = (row["qid"], row["judge_correct"])
            if key in seen:
                continue
            seen.add(key)
            unique.append(row)
        chosen.extend(unique[:quota])
    return chosen


def write_sheet(rows: List[dict]) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    # utf-8-sig：Excel 直接双击打开不会乱码（Windows 上很重要）
    with SHEET.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["序号", "题型", "问题", "标准答案", "系统答案", "我的判断(对/错)"])
        for i, r in enumerate(rows, 1):
            writer.writerow([i, TYPE_TITLE[r["type"]], r["question"],
                             r["standard_answer"], r["answer"], ""])

    KEY.write_text(json.dumps(
        [{"n": i, "group": r["group"], "seed": r["seed"], "qid": r["qid"],
          "type": r["type"], "judge_correct": r["judge_correct"]}
         for i, r in enumerate(rows, 1)],
        ensure_ascii=False, indent=1), encoding="utf-8")

    lines = ["# 判分口径（填表前看一遍）", "",
             "判「对」的条件（按题型）：", ""]
    for cat in ("answerable", "gap", "outdated", "no_answer"):
        desc, rule = TYPE_RULES_V2[cat]
        lines += [f"## {TYPE_TITLE[cat]}（{cat}）", f"- 题型说明：{desc}",
                  f"- 判定规则：{rule.replace(chr(10), ' ')}", ""]
    lines += ["## 怎么填",
              "- 在 CSV 的「我的判断(对/错)」列填 `对` 或 `错`；拿不准就留空（空的不计入统计）。",
              "- 不要看 `judge_audit_key.json`——那是判分器结论，标完才算分。"]
    RUBRIC.write_text("\n".join(lines), encoding="utf-8")


def load_key() -> Dict[int, dict]:
    return {row["n"]: row for row in json.loads(KEY.read_text(encoding="utf-8"))}


def parse_verdict(raw: str) -> Optional[bool]:
    text = (raw or "").strip().lower()
    if not text:
        return None
    if text in YES:
        return True
    if text in NO:
        return False
    return None


def cohens_kappa(pairs: List[tuple]) -> Optional[float]:
    """二分类 κ。pairs = [(human, judge), ...]；只有一边有值的不进来。"""
    if not pairs:
        return None
    n = len(pairs)
    agree = sum(1 for h, j in pairs if h == j)
    po = agree / n
    p_h = sum(1 for h, _ in pairs if h) / n
    p_j = sum(1 for _, j in pairs if j) / n
    pe = p_h * p_j + (1 - p_h) * (1 - p_j)
    if pe >= 1:
        return None
    return round((po - pe) / (1 - pe), 4)


def read_sheet_rows(path: Path = SHEET) -> List[dict]:
    """读 CSV，容忍 Excel 存成 GBK / UTF-8 / UTF-8-BOM（Windows 上很容易发生）。"""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        return list(csv.DictReader(text.splitlines()))
    raise SystemExit(f"✗ 读不了 {path}（编码不对）——用 Excel「另存为 CSV UTF-8」再试")


def score(sheet: Path = SHEET, labels_source: str = "human") -> int:
    key = load_key()
    rows = read_sheet_rows(sheet)
    pairs, missing, details = [], [], []
    for row in rows:
        n = int(row["序号"])
        human = parse_verdict(row.get("我的判断(对/错)") or "")
        if human is None:
            missing.append(n)
            continue
        judge = key[n]["judge_correct"]
        pairs.append((human, judge))
        details.append({
            "n": n, "qid": key[n]["qid"], "group": key[n]["group"],
            "type": key[n]["type"], "human_correct": human, "judge_correct": judge,
            "agree": human == judge,
            "question": row["问题"], "system_answer": row["系统答案"][:200],
        })

    if not pairs:
        print("✗ 表里还没有任何判断，先填「我的判断(对/错)」列")
        return 1

    agree = sum(1 for d in details if d["agree"])
    kappa = cohens_kappa(pairs)
    result = {
        "labels_source": labels_source,
        "n_scored": len(pairs),
        "n_unfilled": len(missing),
        "agreement": round(agree / len(pairs), 4),
        "kappa": kappa,
        "human_correct_rate": round(sum(1 for h, _ in pairs if h) / len(pairs), 4),
        "judge_correct_rate": round(sum(1 for _, j in pairs if j) / len(pairs), 4),
        "disagreements": [d for d in details if not d["agree"]],
        "by_type": {},
    }
    for cat in QUOTA:
        rows_cat = [d for d in details if d["type"] == cat]
        if rows_cat:
            result["by_type"][cat] = {
                "n": len(rows_cat),
                "agreement": round(sum(1 for d in rows_cat if d["agree"]) / len(rows_cat), 4),
            }

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已统计 {len(pairs)} 条（未填 {len(missing)} 条）")
    print(f"一致率 {result['agreement']:.1%}｜Cohen's κ = {kappa}")
    print(f"人判对率 {result['human_correct_rate']:.1%}｜"
          f"判分器对率 {result['judge_correct_rate']:.1%}")
    for cat, v in result["by_type"].items():
        print(f"   {TYPE_TITLE[cat]:<4} n={v['n']:<3} 一致率 {v['agreement']:.0%}")
    if result["disagreements"]:
        print("\n不一致的条目（要逐条看为什么）：")
        for d in result["disagreements"]:
            print(f"  #{d['n']} {d['qid']}({d['group']}) 题型={d['type']} "
                  f"人判={'对' if d['human_correct'] else '错'} "
                  f"判分器={'对' if d['judge_correct'] else '错'}")
            print(f"     问：{d['question'][:60]}")
            print(f"     答：{d['system_answer'][:90]}")
    print(f"\n结果 → {OUT.relative_to(_ROOT)}")
    return 0


def compare_rules() -> int:
    """B：同一批样本用 judge-v1 规则再判一遍，看与 judge-v2 的一致率与翻转条目。

    为什么有用：v1/v2 只差 `gap` 一条规则（v1 要求必须拒答）。如果翻转全落在 gap 题上，
    就说明「口径敏感性」是可解释的，而不是模型掘动。
    注意：这不是「换一个模型」——我们没有第二个可用 Key，只能换口径，报告里必须写清。
    """
    from app.llm.client import get_llm  # noqa: PLC0415
    from experiments.judging import (  # noqa: PLC0415
        EXPERIMENT_JUDGE_VERSION,
        JUDGE_VERSION,
        judge,
    )

    key = load_key()
    rows = read_sheet_rows()
    llm = get_llm()
    pairs, flips = [], []
    for row in rows:
        n = int(row["序号"])
        item = {
            "type": key[n]["type"],
            "question": row["问题"],
            "standard_answer": row["标准答案"],
        }
        v1 = judge(llm, item, row["系统答案"])["correct"]
        v2 = key[n]["judge_correct"]
        if v1 is None:
            continue
        pairs.append((v1, v2))
        if v1 != v2:
            flips.append({
                "n": n, "qid": key[n]["qid"], "type": key[n]["type"],
                "v1_correct": v1, "v2_correct": v2,
                "question": row["问题"],
                "system_answer": row["系统答案"][:160],
            })
    kappa = cohens_kappa(pairs)
    agree = sum(1 for a, b in pairs if a == b)
    result = {
        "judge_v1_version": JUDGE_VERSION,
        "judge_v2_version": EXPERIMENT_JUDGE_VERSION,
        "n": len(pairs),
        "agreement": round(agree / len(pairs), 4) if pairs else None,
        "kappa": kappa,
        "flips": flips,
        "flip_types": {t: sum(1 for f in flips if f["type"] == t) for t in QUOTA},
    }
    OUT_RULES.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"v1 vs v2：{len(pairs)} 条｜一致率 {result['agreement']:.1%}｜"
          f"κ={kappa}｜翻转 {len(flips)} 条")
    for t, count in result["flip_types"].items():
        if count:
            print(f"   翻转集中在 {TYPE_TITLE[t]}：{count} 条")
    for f in flips:
        print(f"   #{f['n']} {f['qid']}（{f['type']}）v1={'对' if f['v1_correct'] else '错'} "
              f"v2={'对' if f['v2_correct'] else '错'}")
    print(f"结果 → {OUT_RULES.relative_to(_ROOT)}")
    return 0


def main(argv=None) -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()
    ap = argparse.ArgumentParser(description="判分器人工校验")
    ap.add_argument("--sample", action="store_true", help="生成盲测表")
    ap.add_argument("--score", action="store_true", help="按填好的表算一致率与 κ")
    ap.add_argument("--compare-rules", action="store_true",
                    help="用 judge-v1 规则重判同一批样本，看口径敏感性")
    ap.add_argument("--sheet", help="指定另一份表（如预填表）")
    ap.add_argument("--labels-source", default="human",
                    help="标签来源（写进结果里，防止把 AI 预填说成人工）")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args(argv)

    if args.sample:
        pool = load_pool()
        rows = sample(pool, args.seed)
        write_sheet(rows)
        print(f"池子 {len(pool)} 条 → 抽样 {len(rows)} 条")
        for cat in QUOTA:
            n = sum(1 for r in rows if r["type"] == cat)
            print(f"   {TYPE_TITLE[cat]:<4} {n} 条")
        print(f"\n填这两份：\n  1) {SHEET.relative_to(_ROOT)}（Excel 打开，填最后一列「对/错」）"
              f"\n  2) {RUBRIC.relative_to(_ROOT)}（填之前先看口径）")
        return 0
    if args.score:
        return score(Path(args.sheet) if args.sheet else SHEET, args.labels_source)
    if args.compare_rules:
        return compare_rules()
    print("用 --sample 生成盲测表，或 --score 算结果")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
