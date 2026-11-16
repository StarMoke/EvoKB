#!/usr/bin/env python3
"""Day 9：问题集与知识点清单的一致性校验（纯本地，不调 API、不连库）

为什么要有这个脚本：
- 80 道题里任何一处错，跑到基线才发现就要重花钱重跑，而且数字已经进了 devlog；
- 「测试集 20% 是新知识点」「学习集与测试集同知识点换问法」这两条是整个实验设计的地基
  （设计文档 §9.7），靠人眼看 80 行 JSON 看不出比例对不对；
- 同一套校验方式 Day 21 的错误纠正数据集还要再用一次（调参集 / 留存集按知识点划分）。

校验项：
  1. 文件、字段齐全，qid 唯一（两个文件之间也不许重）
  2. 每题数：学习集 40（15/15/5/5），测试集 40（15/15/5/5）
  3. 测试集 new_kp 恰好 8 道（20%）
  4. kp_id 都能在 knowledge_points.csv 里查到
  5. usage 与题目对得上：learn → 只在学习集；test_new → 只在测试集且 variant=new_kp；
     spare / excluded → 两个文件都不许出现
  6. 同一知识点在同一文件内不得重复出题
  7. 测试集 same_kp 题的 kp_id 必须出现在学习集（否则「换问法」无从谈起）
  8. 同一个 kp_id 内的 question 文本不得重复（换问法不能敷衍）
  9. excluded（与入库重叠）的知识点不得出现在任何缺口题里
 10. 标准答案非空

用法: uv run python scripts/check_questions.py
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DATA = _PROJECT_ROOT / "data" / "questions"

CATEGORIES = ("answerable", "gap", "outdated", "no_answer")
EXPECTED_PER_SPLIT = {"answerable": 15, "gap": 15, "outdated": 5, "no_answer": 5}
REQUIRED_Q_FIELDS = {
    "qid", "question", "type", "kp_id", "standard_answer",
    "source_doc", "source_section", "variant", "note",
}
REQUIRED_KP_FIELDS = {
    "kp_id", "category", "fact", "standard_answer", "source_doc",
    "source_section", "in_kb", "overlap", "usage", "check_qa_seen", "note",
}

errors: list[str] = []
warnings: list[str] = []


def fail(msg: str) -> None:
    errors.append(msg)


def load_kps() -> dict[str, dict]:
    path = DATA / "knowledge_points.csv"
    if not path.exists():
        fail(f"缺少 {path.name}")
        return {}
    # encoding 用 utf-8-sig：Excel / GBK 控制台另存过的 CSV 可能带 BOM
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        fail("knowledge_points.csv 是空的")
        return {}
    missing = REQUIRED_KP_FIELDS - set(rows[0].keys())
    if missing:
        fail(f"knowledge_points.csv 缺列：{sorted(missing)}")
    kps = {}
    for r in rows:
        kp_id = (r.get("kp_id") or "").strip()
        if not kp_id:
            fail("存在 kp_id 为空的行")
            continue
        if kp_id in kps:
            fail(f"kp_id 重复：{kp_id}")
        kps[kp_id] = {k: (v or "").strip() for k, v in r.items()}
    return kps


def load_questions(name: str) -> list[dict]:
    path = DATA / name
    if not path.exists():
        fail(f"缺少 {name}")
        return []
    out = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            q = json.loads(line)
        except json.JSONDecodeError as e:
            fail(f"{name}:{lineno} 不是合法 JSON：{e}")
            continue
        missing = REQUIRED_Q_FIELDS - set(q.keys())
        if missing:
            fail(f"{name}:{lineno} 缺字段：{sorted(missing)}")
        out.append(q)
    return out


def main() -> int:
    kps = load_kps()
    learn = load_questions("learn.jsonl")
    test = load_questions("test.jsonl")

    if not learn or not test:
        for e in errors:
            print(f"✗ {e}")
        return 1

    # 1. qid 唯一（跨文件）
    seen_qid: dict[str, str] = {}
    for split, qs in (("learn", learn), ("test", test)):
        for q in qs:
            qid = q["qid"]
            if qid in seen_qid:
                fail(f"qid 重复：{qid}（{seen_qid[qid]} 与 {split}）")
            seen_qid[qid] = split
            if not qid.startswith("L-" if split == "learn" else "T-"):
                fail(f"{qid} 的 qid 前缀与文件不符（learn 用 L-，test 用 T-）")

    # 2. 数量与类型分布
    for split, qs in (("学习集", learn), ("测试集", test)):
        counts = Counter(q["type"] for q in qs)
        if len(qs) != 40:
            fail(f"{split}共 {len(qs)} 题，应为 40")
        for cat in CATEGORIES:
            want = EXPECTED_PER_SPLIT[cat]
            if counts[cat] != want:
                fail(f"{split}的 {cat} 题应为 {want} 道，实际 {counts[cat]}")
        unknown = set(counts) - set(CATEGORIES)
        if unknown:
            fail(f"{split}出现未知 type：{sorted(unknown)}")

    # 3. 测试集新知识点比例
    new_kp = [q for q in test if q["variant"] == "new_kp"]
    if len(new_kp) != 8:
        fail(f"测试集 new_kp 应为 8 道（40 的 20%），实际 {len(new_kp)}")
    bad_variant = {q["variant"] for q in test} - {"same_kp", "new_kp"}
    if bad_variant:
        fail(f"测试集出现非法 variant：{sorted(bad_variant)}")

    # 4/5. kp_id 存在性 + usage 一致性
    learn_kp_ids = {q["kp_id"] for q in learn}
    for split, qs in (("learn.jsonl", learn), ("test.jsonl", test)):
        for q in qs:
            kp = kps.get(q["kp_id"])
            if kp is None:
                fail(f"{q['qid']} 的 kp_id 不在清单里：{q['kp_id']}")
                continue
            usage = kp["usage"]
            # usage=learn 的知识点在测试集里是「同知识点换问法」，这是 §9.7 的核心设计，
            # 所以允许出现——但必须标 same_kp，不能谎称新知识点。
            if usage == "learn" and split == "test.jsonl" and q["variant"] != "same_kp":
                fail(f"{q['qid']} 用 usage=learn 的知识点，在测试集里"
                     f"必须标 variant=same_kp，实际 {q['variant']}")
            if usage == "test_new":
                if split != "test.jsonl":
                    fail(f"{q['qid']} 用了 usage=test_new 的知识点，它只该出现在测试集")
                if q["variant"] != "new_kp":
                    fail(f"{q['qid']} 用 test_new 知识点但 variant={q['variant']}，应为 new_kp")
            if usage in ("excluded", "spare"):
                fail(f"{q['qid']} 用了 usage={usage} 的知识点 {q['kp_id']}，不该进题目")
            if kp["category"] != q["type"]:
                fail(f"{q['qid']} 的 type={q['type']} 与知识点的 category={kp['category']} 不一致")

    # 清单里标 learn 的知识点，必须真的在学习集里出现
    for kp_id, kp in kps.items():
        if kp["usage"] == "learn" and kp_id not in learn_kp_ids:
            fail(f"知识点 {kp_id} 标了 usage=learn，但学习集里没有对应的题")

    # 6. 同一文件内知识点不重复
    for split, qs in (("学习集", learn), ("测试集", test)):
        dup = [kp for kp, n in Counter(q["kp_id"] for q in qs).items() if n > 1]
        if dup:
            fail(f"{split}里同一知识点出了多道题：{sorted(dup)}")

    # 7. 测试集 same_kp 必须能在学习集里找到同知识点
    for q in test:
        if q["variant"] == "same_kp" and q["kp_id"] not in learn_kp_ids:
            fail(f"{q['qid']} 标了 same_kp，但知识点 {q['kp_id']} 不在学习集里")

    # 8. 同知识点内问法不得重复（包括跨文件）
    by_kp: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for split, qs in (("learn", learn), ("test", test)):
        for q in qs:
            by_kp[q["kp_id"]].append((q["qid"], q["question"]))
    for kp_id, items in by_kp.items():
        texts = Counter(text for _, text in items)
        for text, n in texts.items():
            if n > 1:
                fail(f"知识点 {kp_id} 有 {n} 道题的题目文本完全相同：{text}")

    # 9. excluded（与入库文档重叠）不得出现在缺口题
    for split, qs in (("学习集", learn), ("测试集", test)):
        for q in qs:
            if q["type"] != "gap":
                continue
            kp = kps.get(q["kp_id"])
            if kp and kp["overlap"] == "是":
                fail(f"{q['qid']} 是缺口题，但知识点 {q['kp_id']} 与入库文档重叠，"
                     f"只能算「部分可答」")

    # 10. 标准答案非空
    for split, qs in (("学习集", learn), ("测试集", test)):
        for q in qs:
            if not q["standard_answer"].strip():
                fail(f"{q['qid']} 标准答案为空")
            if (q["type"] == "no_answer" and "不得编造" not in q["standard_answer"]):
                warnings.append(f"{q['qid']} 是无答案题，标准答案里最好写明「不得编造」")

    # ---------- 报告 ----------
    print("=" * 66)
    print("问题集校验")
    print("=" * 66)
    for split, qs in (("学习集", learn), ("测试集", test)):
        c = Counter(q["type"] for q in qs)
        v = Counter(q["variant"] for q in qs)
        detail = "  ".join(f"{k}={c[k]}" for k in CATEGORIES)
        print(f"{split}: {len(qs)} 题  {detail}")
        if split == "测试集":
            print(f"          variant: same_kp={v['same_kp']}  new_kp={v['new_kp']}"
                  f"  （新知识点占 {v['new_kp'] / max(len(qs), 1):.0%}）")
    usages = Counter(k["usage"] for k in kps.values())
    print(f"知识点: {len(kps)} 个  "
          + "  ".join(f"{u}={n}" for u, n in sorted(usages.items())))

    for w in warnings:
        print(f"! 提示：{w}")

    if errors:
        print(f"\n✗ {len(errors)} 项不通过：")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("\n✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
