#!/usr/bin/env python3
r"""Day 21 组装：把 raw/*.json 拼成 data/corrections/labeled.jsonl，并跑整批校验。

为什么单独一步：生成（gen_corrections.py）只负责「一个知识点一份原始件」，
   字段标准化、qid 分配、kind 归一、逐条 + 整批复核都在这里，
   这样「重生成某个知识点」不用重跑整套，也不会写出半成品。

字段含义见 data/corrections/README.md §2。

用法:
  uv run python scripts/build_corrections.py
  uv run python scripts/build_corrections.py --raw-dir <dir> --out <file>
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

import corrections_lib as lib  # noqa: E402
from check_corrections import (  # noqa: E402
    ALLOWED_KINDS,
    check_dataset,
    problems_for_kp,
    quotas,
)

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DEFAULT_RAW = _PROJECT_ROOT / ".cache" / "corrections" / "raw"
DEFAULT_OUT = lib.CORRECTIONS / "labeled.jsonl"
SPARE_PREFIX = {"answerable": "S-A", "gap": "S-G", "outdated": "S-O", "no_answer": "S-N"}


def question_index() -> tuple[dict[str, str], dict[str, str]]:
    """kp_id → 原问题 / kp_id → 题号（只来自 learn.jsonl，测试集一律不打开）。"""
    by_kp: dict[str, str] = {}
    qid: dict[str, str] = {}
    for line in (lib.QUESTIONS / "learn.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        by_kp[q["kp_id"]] = q["question"]
        qid[q["kp_id"]] = q["qid"]
    return by_kp, qid


def assign_qids(kps: list[dict], qid_by_kp: dict[str, str]) -> None:
    """spare 知识点在题库里没有题号，按类别顺序补 S-A-01 / S-G-01 / S-O-01。"""
    spare_counter: Counter[str] = Counter()
    for kp in sorted(kps, key=lambda k: k["kp_id"]):
        if kp["kp_id"] not in qid_by_kp:
            spare_counter[kp["category"]] += 1
            qid_by_kp[kp["kp_id"]] = (
                f"{SPARE_PREFIX[kp['category']]}-{spare_counter[kp['category']]:02d}"
            )


def build_records(raw_dir: Path) -> tuple[list[dict], list[str]]:
    kps = lib.working_kps(lib.load_kps())
    split = lib.split_kps(kps)
    q_by_kp, qid_by_kp = question_index()
    assign_qids(kps, qid_by_kp)

    records: list[dict] = []
    problems_all: list[str] = []
    for kp in sorted(kps, key=lambda k: (split[k["kp_id"]], k["kp_id"])):
        if kp["kp_id"] in lib.RECORD_EXCLUDED:
            continue  # 记录层排除（口径重叠，见 corrections_lib）
        raw_path = raw_dir / f"{kp['kp_id']}.json"
        if not raw_path.exists():
            problems_all.append(f"{kp['kp_id']} 没有生成原始件")
            continue
        rec = json.loads(raw_path.read_text(encoding="utf-8"))
        rec["origin"] = q_by_kp.get(kp["kp_id"]) or rec["raw"].get("origin_question", "")
        probs = problems_for_kp(rec)
        if probs:
            problems_all += [f"{kp['kp_id']}: {p}" for p in probs]
            continue

        raw = rec["raw"]
        base = {
            "qid": qid_by_kp[kp["kp_id"]],
            "kp_id": kp["kp_id"],
            "origin": rec["origin"],
            "correct_answer": kp["standard_answer"],
            "type": rec["type"],
            "origin_type": rec["origin_type"],
            "split": split[kp["kp_id"]],
            "source_doc": kp["source_doc"],
            "source_section": kp["source_section"],
            "corpus_file": rec["corpus_file"],
        }
        if rec["type"] == "wrong" or rec.get("mode") == "gap":
            records.append({
                **base,
                "cid": f"{base['qid']}-c",
                "correction": raw["correct_correction"].strip(),
                "is_correct": True,
                "kind": "correct",
                "note": "正确说法（照语料原文，未改写事实）",
                "evidence_quote": raw["evidence_quote"].strip(),
            })
        labels = rec.get("kind_label") or []
        for i, v in enumerate(raw["variants"], 1):
            # kind 来自独立分类调用（gen_corrections.py --relabel 可重算）；缺就退回模型自报
            kind = labels[i - 1] if i - 1 < len(labels) else v["kind"]
            if kind not in ALLOWED_KINDS:
                kind = "other"
            note = v["note"]
            records.append({
                **base,
                "cid": f"{base['qid']}-e{i}",
                "correction": v["text"].strip(),
                "is_correct": False,
                "kind": kind,
                "note": note,
                "evidence_quote": "",
            })
    return records, problems_all


def print_stats(records: list[dict]) -> None:
    q = quotas(records)
    print("\n按 split × type × is_correct 统计：")
    c = Counter((r["split"], r["type"], "正确" if r["is_correct"] else "错误") for r in records)
    for key in sorted(c):
        print(f"  {key[0]:8s} {key[1]:8s} {key[2]:3s} {c[key]:4d}")
    print("\n留存集配额（计划验收：答错类≥15、缺口类≥15、正确≥20）：")
    print("  答错类错误", q["heldout_wrong_errors"])
    print("  缺口类错误", q["heldout_missing_errors"])
    print("  正确纠正  ", q["heldout_correct"])
    print("\n按 origin_type 统计：", dict(Counter(r["origin_type"] for r in records)))
    print("kind 分布：", dict(Counter(r["kind"] for r in records)))
    print("错误版本条数（kind 由独立分类调用给出）：",
          sum(1 for r in records if not r["is_correct"]))
    per_kp = defaultdict(int)
    for r in records:
        per_kp[r["kp_id"]] += 1
    print("知识点覆盖：", len(per_kp), "个；条数分布：", dict(Counter(per_kp.values())))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", default=str(DEFAULT_RAW))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    raw_dir, out = Path(args.raw_dir), Path(args.out)
    if not raw_dir.exists():
        print(f"原始件目录不存在：{raw_dir}\n先跑 uv run python scripts/gen_corrections.py")
        return 1

    records, problems_all = build_records(raw_dir)
    if problems_all:
        # 任何一个知识点没通过都不写文件：静默跳过会让「知识点覆盖率」悄悄变小
        print(f"有 {len(problems_all)} 处逐条校验问题，不写文件：")
        for p in problems_all:
            print("  x", p)
        return 1

    kps = lib.working_kps(lib.load_kps())
    split = lib.split_kps(kps)
    errors, warnings = check_dataset(records, kps, split)
    if errors:
        print("整批校验未通过，不写文件：")
        for e in errors:
            print("  x", e)
        return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"写入 {out}：{len(records)} 条")
    print_stats(records)
    if warnings:
        print("\n警告（人工审核重点）：")
        for w in warnings[:20]:
            print("  !", w)
    print("\n下一步：uv run python scripts/check_corrections.py && "
          "uv run python scripts/review_corrections.py --split heldout")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
