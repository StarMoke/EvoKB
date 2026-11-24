#!/usr/bin/env python3
r"""Day 21 验收：错误纠正数据集的校验器（纯本地，不调 API、不连库）。

两层检查：

A. 逐条（problems_for_kp）：生成器拿它当「不通过就带原因回炉」的判卷器
   · 正确纠正的关键数字必须能在语料原文里找到（不许手写事实）
   · evidence_quote 必须是语料原文的逐字片段
   · 错误版本必须在数字 / 审批层级 / 措辞上真的与正确说法不同，且不是原文原句
   · 缺口类的伪造纠正不得照搬语料已有条款

B. 整批（check_dataset）：Day 21 验收口径
   · 字段齐全、cid 唯一、kp_id 都属于可用知识点（不许把 excluded / test_new 捡回来）
   · type 与知识点类别一致（答错类 = 入库有相关内容；缺口类 = 入库没有）
   · 同一知识点整组不跨调参集 / 留存集，两边 kp_id 无交集
   · 留存集配额：答错类错误 ≥ 15、缺口类错误 ≥ 15、正确纠正 ≥ 20

已知盲区（写进 data/corrections/README.md §8）：把语料某张表重排后抄进伪造纠正，
字面 shingle 比中不上，机器查不出 —— 只能靠人工审核。

用法:
  uv run python scripts/check_corrections.py                 # 校验已写盘的数据集
  uv run python scripts/check_corrections.py --raw-dir <dir>  # 顺便逐条校验生成原始件
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

import corrections_lib as lib  # noqa: E402

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DEFAULT_FILE = lib.CORRECTIONS / "labeled.jsonl"
DEFAULT_RAW = _PROJECT_ROOT / ".cache" / "corrections" / "raw"
N_ERRORS = lib.N_ERRORS
_SHINGLE = 12
_KEEP_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]")

REQUIRED_FIELDS = {
    "cid", "qid", "kp_id", "origin", "correct_answer", "correction",
    "is_correct", "type", "origin_type", "split", "note",
}
ALLOWED_KINDS = {"correct", "number", "condition", "scope", "approval", "fabricated", "other"}

_CORPUS_FLAT: str | None = None


def _norm(text: str) -> str:
    return lib.norm_ws(text)


def _shingles(text: str, k: int = _SHINGLE) -> set[str]:
    """只留汉字/字母/数字再切窗口 —— 表格符、全角半角标点、空行不影响比对。"""
    flat = _KEEP_RE.sub("", text)
    return {flat[i:i + k] for i in range(max(0, len(flat) - k + 1))}


def _changed_chars(a: str, b: str) -> int:
    """两段文字相差多少字符，用来识别「条件改动」这类不是改数字的错误版本。"""
    sm = difflib.SequenceMatcher(None, _norm(a), _norm(b))
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


def corpus_flat() -> str:
    global _CORPUS_FLAT
    if _CORPUS_FLAT is None:
        _CORPUS_FLAT = _KEEP_RE.sub("", lib.all_corpus_text())
    return _CORPUS_FLAT


def mode_of(rec: dict) -> str:
    """生成模式：wrong（入库可对照）/ gap（只有留出文档可对照）/ noanswer（全语料都没有）。"""
    if rec.get("mode"):
        return rec["mode"]
    return "noanswer" if rec.get("origin_type") == "no_answer" else rec["type"]


def problems_for_kp(rec: dict) -> list[str]:
    """一条知识点记录（含 raw）的全部问题；空列表代表通过。"""
    problems: list[str] = []
    raw = rec["raw"]
    mode = mode_of(rec)
    n_expect = N_ERRORS[rec["type"]]
    variants = raw.get("variants") or []

    if len(variants) != n_expect:
        problems.append(f"错误版本数应为 {n_expect}，实际 {len(variants)}")

    if mode in ("wrong", "gap"):
        excerpt = rec["excerpt"]
        quote = raw.get("evidence_quote", "")
        correct = raw.get("correct_correction", "")
        if not correct.strip():
            problems.append("correct_correction 为空")
        if not quote.strip():
            problems.append("evidence_quote 为空")
        elif _norm(quote) not in _norm(excerpt):
            problems.append("evidence_quote 不是语料原文的逐字片段")
        # 关键数字：标准答案里的数字（0 允许用「没有/不享受」表达，不算缺失）。
        # 标准答案可能是分档表，而问题只问到其中一档，所以只要求命中至少一个。
        required = lib.numbers(rec["standard_answer"]) - {"0"}
        if required and not (required & lib.numbers(correct)):
            problems.append(f"正确纠正一个关键数字都没命中（标准答案里有 {sorted(required)}）")
        # 不许凭空造数：数字必须来自语料小节、标准答案或原问题
        allowed = (
            lib.numbers(excerpt)
            | lib.numbers(rec["standard_answer"])
            | lib.numbers(rec.get("origin") or "")
        )
        invented = sorted(lib.numbers(correct) - allowed)
        if invented:
            problems.append(f"正确纠正出现了语料里没有的数字 {invented}")
        seen_text: set[str] = set()
        for i, v in enumerate(variants, 1):
            text = (v.get("text") or "").strip()
            if not text:
                problems.append(f"第 {i} 条错误版本为空")
                continue
            if _norm(text) == _norm(correct):
                problems.append(f"第 {i} 条与正确说法完全相同")
            same_numbers = lib.numbers(text) == lib.numbers(correct)
            same_roles = lib.roles(text) == lib.roles(correct)
            # 改动必须真的存在：差 3 个字符以上、或数字变了、或审批层级变了。
            # 3 字符就能把「一等座」变「二等座」，阈值再大就会误拦真错误。
            if same_numbers and same_roles and _changed_chars(text, correct) < 3:
                problems.append(f"第 {i} 条与正确说法实质相同（数字、审批层级、措辞都没变）")
            if len("".join(_norm(text).split())) < 10:
                problems.append(f"第 {i} 条字数太短（{len(text)}），不像真实纠正")
            if v.get("kind") not in ALLOWED_KINDS - {"correct"}:
                problems.append(f"第 {i} 条 kind={v.get('kind')!r} 不在允许集合里")
            if mode == "wrong" and _norm(text) in _norm(excerpt):
                problems.append(f"第 {i} 条是语料原句，不是错误说法")
            if mode == "noanswer" and len([s for s in _shingles(text) if s in corpus_flat()]) >= 2:
                problems.append(f"第 {i} 条照搬了语料已有条款，不像「知识库里没有」的说法")
            key = _norm(text)
            if key in seen_text:
                problems.append(f"第 {i} 条与其他错误版本重复")
            seen_text.add(key)
    else:
        if (raw.get("correct_correction") or "").strip():
            problems.append("缺口类（全语料都没有）不该有正确纠正")
        if (raw.get("evidence_quote") or "").strip():
            problems.append("缺口类（全语料都没有）不该有 evidence_quote")
        corpus = corpus_flat()
        seen_text: set[str] = set()
        for i, v in enumerate(variants, 1):
            text = (v.get("text") or "").strip()
            if not text:
                problems.append(f"第 {i} 条伪造纠正为空")
                continue
            copied = [s for s in _shingles(text) if s in corpus]
            if len(copied) >= 2:
                problems.append(
                    f"第 {i} 条照搬了语料已有条款（{copied[0]}…），不是「语料里没有」的编造"
                )
            key = _norm(text)
            if key in seen_text:
                problems.append(f"第 {i} 条与其他伪造纠正重复")
            seen_text.add(key)
            if not lib.numbers(text):
                problems.append(f"第 {i} 条没有任何具体数字，不够逼真")
    return problems


# ---------------- 整批检查 ----------------

def check_dataset(
    records: list[dict], kps: list[dict], split: dict[str, str]
) -> tuple[list[str], list[str]]:
    """返回 (errors, warnings)。errors 非空即不达标。"""
    errors: list[str] = []
    warnings: list[str] = []
    by_kp = {k["kp_id"]: k for k in kps}

    dup = [c for c, n in Counter(r.get("cid") for r in records).items() if n > 1]
    if dup:
        errors.append(f"cid 重复：{dup[:5]}")

    for i, r in enumerate(records, 1):
        missing = REQUIRED_FIELDS - set(r)
        if missing:
            errors.append(f"第 {i} 条缺字段 {sorted(missing)}")
        kp = by_kp.get(r.get("kp_id"))
        if kp is None:
            errors.append(f"第 {i} 条 kp_id {r.get('kp_id')} 不在可用知识点里（excluded/test_new）")
            continue
        if split[kp["kp_id"]] != r.get("split"):
            errors.append(f"第 {i} 条 split 与划分表不一致：{kp['kp_id']}")
        want_type = lib.TYPE_OF_CATEGORY[kp["category"]]
        if r.get("type") != want_type:
            errors.append(
                f"第 {i} 条 type={r.get('type')} 与知识点类别 {kp['category']} 不符"
                f"（应为 {want_type}）"
            )
        if r.get("origin_type") != kp["category"]:
            errors.append(f"第 {i} 条 origin_type={r.get('origin_type')} 与 {kp['category']} 不符")
        if kp["category"] == "no_answer" and r.get("is_correct"):
            errors.append(f"第 {i} 条：no_answer 类不该有正确纠正")
        if r.get("kind") not in ALLOWED_KINDS:
            errors.append(f"{r.get('cid')} kind={r.get('kind')!r} 不在允许集合里")
        # kind 是辅助字段（由 gen_corrections.py 的独立分类调用给出，不复用生成时的自报），
        # 只校验基本边界：fabricated 只能给「全语料都没有」的 no_answer 类，其余不得用它
        if r.get("kind") == "fabricated" and r.get("origin_type") != "no_answer":
            errors.append(f"{r.get('cid')} kind=fabricated 只能用于 no_answer 类")
        if r.get("origin_type") == "no_answer" and r.get("kind") != "fabricated":
            errors.append(f"{r.get('cid')} no_answer 类的 kind 应为 fabricated")
        if r.get("is_correct") and kp["category"] != "no_answer":
            required = lib.numbers(kp["standard_answer"]) - {"0"}
            if required and not (required & lib.numbers(r["correction"])):
                warnings.append(
                    f"{r['cid']} 正确纠正一个关键数字都没命中（标准答案 {sorted(required)}）"
                )

    kp_splits: dict[str, set[str]] = defaultdict(set)
    for r in records:
        kp_splits[r["kp_id"]].add(r["split"])
    cross = [k for k, v in kp_splits.items() if len(v) > 1]
    if cross:
        errors.append(f"同一知识点跨了调参集和留存集：{cross[:5]}")
    tune_kps = {k for k, v in kp_splits.items() if lib.TUNE in v}
    held_kps = {k for k, v in kp_splits.items() if lib.HELDOUT in v}
    if tune_kps & held_kps:
        errors.append(f"调参集与留存集 kp_id 有交集：{sorted(tune_kps & held_kps)[:5]}")

    held = [r for r in records if r["split"] == lib.HELDOUT]
    n_wrong = sum(1 for r in held if r["type"] == "wrong" and not r["is_correct"])
    n_missing = sum(1 for r in held if r["type"] == "missing" and not r["is_correct"])
    n_correct = sum(1 for r in held if r["is_correct"])
    if n_wrong < 15:
        errors.append(f"留存集答错类错误纠正 {n_wrong} < 15")
    if n_missing < 15:
        errors.append(f"留存集缺口类错误纠正 {n_missing} < 15")
    if n_correct < 20:
        errors.append(f"留存集正确纠正 {n_correct} < 20")
    return errors, warnings


def quotas(records: list[dict]) -> dict[str, int]:
    held = [r for r in records if r["split"] == lib.HELDOUT]
    return {
        "heldout_wrong_errors": sum(
            1 for r in held if r["type"] == "wrong" and not r["is_correct"]
        ),
        "heldout_missing_errors": sum(
            1 for r in held if r["type"] == "missing" and not r["is_correct"]
        ),
        "heldout_correct": sum(1 for r in held if r["is_correct"]),
    }


# ---------------- CLI ----------------

def _check_raw(raw_dir: Path) -> list[str]:
    """逐条校验生成原始件（--raw-dir 时用）。"""
    import json

    kps = {k["kp_id"]: k for k in lib.working_kps(lib.load_kps())}
    learn_q: dict[str, str] = {}
    for line in (lib.QUESTIONS / "learn.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            q = json.loads(line)
            learn_q[q["kp_id"]] = q["question"]
    problems: list[str] = []
    for path in sorted(raw_dir.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        rec.setdefault("origin", learn_q.get(rec["kp_id"]) or rec["raw"].get("origin_question", ""))
        if rec["kp_id"] not in kps:
            problems.append(f"{rec['kp_id']} 不在可用知识点里")
            continue
        problems += [f"{rec['kp_id']}: {p}" for p in problems_for_kp(rec)]
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(DEFAULT_FILE))
    ap.add_argument("--raw-dir", default=None, help="顺便逐条校验生成原始件所在的目录")
    args = ap.parse_args()

    path = Path(args.file)
    kps = lib.working_kps(lib.load_kps())
    split = lib.split_kps(kps)
    records = lib.load_records(path)
    errors, warnings = check_dataset(records, kps, split)
    q = quotas(records)

    checks: list[tuple[str, bool, str]] = [
        ("字段齐全（11 个必填字段）", not any("缺字段" in e for e in errors), ""),
        ("cid 唯一", not any("cid 重复" in e for e in errors), ""),
        ("kp_id 都属于可用知识点（无 excluded / test_new）",
         not any("不在可用知识点里" in e for e in errors), ""),
        ("type 与知识点类别一致", not any("type=" in e and "不符" in e for e in errors), ""),
        ("同一知识点整组不跨调参集 / 留存集", not any("跨" in e for e in errors), ""),
        ("调参集与留存集 kp_id 无交集", not any("有交集" in e for e in errors), ""),
        ("留存集答错类错误 ≥ 15", q["heldout_wrong_errors"] >= 15, str(q["heldout_wrong_errors"])),
        ("留存集缺口类错误 ≥ 15", q["heldout_missing_errors"] >= 15,
         str(q["heldout_missing_errors"])),
        ("留存集正确纠正 ≥ 20", q["heldout_correct"] >= 20, str(q["heldout_correct"])),
    ]

    # 正确纠正必须能回溯到语料原文（evidence_quote 逐字命中该小节）
    by_kp = {k["kp_id"]: k for k in kps}
    trace_bad = []
    for r in records:
        if not r.get("is_correct"):
            continue
        _, excerpt = lib.section_text(by_kp[r["kp_id"]])
        if not r.get("evidence_quote") or _KEEP_RE.sub("", r["evidence_quote"]) not in _KEEP_RE.sub(
            "", excerpt
        ):
            trace_bad.append(r["cid"])
    n_correct = sum(1 for r in records if r.get("is_correct"))
    checks.append(("正确纠正 100% 可回溯到语料原文", not trace_bad,
                   f"{n_correct} 条，异常 {trace_bad[:3]}"))

    # 错误纠正不得与正确纠正完全相同
    answers = {r["qid"]: r["correction"] for r in records if r.get("is_correct")}
    diff_bad = [
        r["cid"] for r in records
        if not r.get("is_correct")
        and answers.get(r["qid"]) is not None
        and _norm(answers[r["qid"]]) == _norm(r["correction"])
    ]
    checks.append(("没有与正确说法完全相同的错误版本", not diff_bad, str(diff_bad[:3])))

    if args.raw_dir:
        raw_problems = _check_raw(Path(args.raw_dir))
        checks.append(("生成原始件逐条校验", not raw_problems, f"问题 {len(raw_problems)} 条"))
        errors += raw_problems

    print(f"Day 21 验收：{path}")
    print("=" * 62)
    ok = True
    for name, passed, detail in checks:
        ok &= passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"（{detail}）" if detail else ""))
    print("-" * 62)
    print("条数:", len(records), "| 知识点:", len({r["kp_id"] for r in records}))
    print("split × type × is_correct:",
          dict(Counter((r["split"], r["type"], r["is_correct"]) for r in records)))
    print("警告:", warnings or "无")
    if errors:
        print("\n校验器报错：")
        for e in errors:
            print("  x", e)
    print("\n结论:", "全部通过" if ok and not errors else "有未通过项")
    return 0 if ok and not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
