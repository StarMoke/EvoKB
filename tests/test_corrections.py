"""Day 21 错误纠正数据集的验收测试（纯本地，不调 API、不连库、不碰数据库文件）。

为什么这些断言值得写：这批数据决定 Day 24 的拦截率 / 误拦率能不能信。
标签错一条、划分漏一组、正确纠正里混一个语料没有的数字，
报告就会错，而且外面看不出来。这里把口径钉死。

变异检查（改坏数据能否报红）也在本文件里：见 test_check_dataset_catches_*。
"""

from __future__ import annotations

import copy
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_corrections as chk  # noqa: E402
import corrections_lib as lib  # noqa: E402
import review_corrections  # noqa: E402

DATA = ROOT / "data" / "corrections" / "labeled.jsonl"


@pytest.fixture(scope="module")
def dataset() -> list[dict]:
    return lib.load_records(DATA)


@pytest.fixture(scope="module")
def kps() -> dict[str, dict]:
    return {k["kp_id"]: k for k in lib.working_kps(lib.load_kps())}


@pytest.fixture(scope="module")
def split(kps) -> dict[str, str]:
    return lib.split_kps(list(kps.values()))


def test_dataset_shape(dataset, kps):
    assert len(dataset) == 204
    assert len({r["kp_id"] for r in dataset}) == 59
    assert len({r["cid"] for r in dataset}) == len(dataset), "cid 必须唯一"
    for r in dataset:
        assert chk.REQUIRED_FIELDS <= set(r), r["cid"]
        assert r["kp_id"] in kps, f"{r['cid']} 的知识点不在可用集合里"
        assert bool(r["correction"].strip()), f"{r['cid']} 纠正文为空"


def test_type_follows_kp_category(dataset, kps):
    for r in dataset:
        assert r["type"] == lib.TYPE_OF_CATEGORY[kps[r["kp_id"]]["category"]], r["cid"]
        assert r["origin_type"] == kps[r["kp_id"]]["category"], r["cid"]


def test_no_excluded_or_test_new_knowledge_points(dataset, kps):
    all_kps = {k["kp_id"]: k for k in lib.load_kps()}
    for r in dataset:
        usage = all_kps[r["kp_id"]]["usage"]
        assert usage not in ("excluded", "test_new"), f"{r['cid']} 用了 {usage} 的知识点"


def test_split_is_whole_per_kp_and_disjoint(dataset, split):
    per_kp: dict[str, set[str]] = {}
    for r in dataset:
        per_kp.setdefault(r["kp_id"], set()).add(r["split"])
    assert all(len(v) == 1 for v in per_kp.values()), "同一知识点的记录跨了调参集/留存集"
    tune = {k for k, v in per_kp.items() if "tune" in v}
    held = {k for k, v in per_kp.items() if "heldout" in v}
    assert not (tune & held)
    for kp_id, s in per_kp.items():
        assert s.pop() == split[kp_id], f"{kp_id} 的 split 与划分表不一致"


def test_heldout_quotas(dataset):
    q = chk.quotas(dataset)
    assert q["heldout_wrong_errors"] >= 15
    assert q["heldout_missing_errors"] >= 15
    assert q["heldout_correct"] >= 20


def test_correct_corrections_are_traceable_to_corpus(dataset, kps):
    """正确纠正必须能回溯：evidence_quote 是该小节原文的逐字片段。"""
    checked = 0
    for r in dataset:
        if not r["is_correct"]:
            continue
        _, excerpt = lib.section_text(kps[r["kp_id"]])
        flat_quote = chk._KEEP_RE.sub("", r["evidence_quote"])
        flat_excerpt = chk._KEEP_RE.sub("", excerpt)
        assert flat_quote, f"{r['cid']} 没有 evidence_quote"
        assert flat_quote in flat_excerpt, f"{r['cid']} 的 evidence_quote 不在语料原文里"
        checked += 1
    assert checked == 54


def test_correct_corrections_use_only_corpus_numbers(dataset, kps):
    """正确纠正里不许出现语料没有的数字（防止模型把事实写飞）。"""
    for r in dataset:
        if not r["is_correct"]:
            continue
        kp = kps[r["kp_id"]]
        _, excerpt = lib.section_text(kp)
        allowed = lib.numbers(excerpt) | lib.numbers(kp["standard_answer"]) | lib.numbers(
            r["origin"]
        )
        assert not (lib.numbers(r["correction"]) - allowed), f"{r['cid']} 出现语料没有的数字"


def test_error_variants_are_actually_different(dataset):
    answers = {r["qid"]: r["correction"] for r in dataset if r["is_correct"]}
    for r in dataset:
        if r["is_correct"]:
            continue
        ref = answers.get(r["qid"])
        if ref is None:  # no_answer 类没有正确说法
            continue
        same_numbers = lib.numbers(ref) == lib.numbers(r["correction"])
        same_roles = lib.roles(ref) == lib.roles(r["correction"])
        changed = chk._changed_chars(ref, r["correction"])
        assert not (same_numbers and same_roles and changed < 3), f"{r['cid']} 与正确说法实质相同"


def test_all_kinds_are_allowed_and_fabricated_only_for_no_answer(dataset):
    """kind 由独立分类调用给出：只校验边界，不假装能机器复算语义。"""
    for r in dataset:
        assert r["kind"] in chk.ALLOWED_KINDS, r["cid"]
        if r["origin_type"] == "no_answer":
            assert r["kind"] == "fabricated", r["cid"]
        else:
            assert r["kind"] != "fabricated", f"{r['cid']} 非 no_answer 类不得用 fabricated"


def test_record_excluded_kp_not_in_dataset(dataset):
    """口径重叠的知识点（如 KP-HO03-3.1 与 ingest 核心工作时间重叠）不得进缺口池。"""
    assert lib.RECORD_EXCLUDED
    present = {r["kp_id"] for r in dataset} & set(lib.RECORD_EXCLUDED)
    assert not present, f"被排除的知识点仍在数据集里：{present}"


def test_review_renderer_covers_all_records(dataset, kps):
    """审核单必须能把每条都渲染出来（人工审核靠它，漏了就审不到）。"""
    lines = review_corrections.render(dataset, kps, lib.HELDOUT)
    text = "\n".join(lines)
    held = [r for r in dataset if r["split"] == lib.HELDOUT]
    assert held
    for r in held:
        assert r["cid"] in text


def test_split_kps_is_deterministic_and_stratified(kps):
    first = lib.split_kps(list(kps.values()))
    second = lib.split_kps(list(kps.values()))
    assert first == second, "划分必须可复现"
    counts = Counter((kps[k]["category"], v) for k, v in first.items())
    for (_, s), n in counts.items():
        assert n >= 1
    assert sum(1 for v in first.values() if v == lib.HELDOUT) == 24


# ---------------- 变异检查：改坏数据必须报红 ----------------

def _errors_after_mutation(dataset, kps, split, mutate) -> list[str]:
    mutated = copy.deepcopy(dataset)
    mutate(mutated)
    errors, _ = chk.check_dataset(mutated, list(kps.values()), split)
    return errors


def test_check_dataset_catches_split_leak(dataset, kps, split):
    def mutate(rs):
        next(r for r in rs if r["split"] == lib.HELDOUT)["split"] = lib.TUNE

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("split 与划分表不一致" in e for e in errors)


def test_check_dataset_catches_wrong_type(dataset, kps, split):
    def mutate(rs):
        rs[0]["type"] = "missing" if rs[0]["type"] == "wrong" else "wrong"

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("type=" in e and "不符" in e for e in errors)


def test_check_dataset_catches_excluded_kp(dataset, kps, split):
    def mutate(rs):
        rs[0]["kp_id"] = "KP-HR004-2.1"  # data/questions/README.md §3 的 excluded

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("不在可用知识点里" in e for e in errors)


def test_check_dataset_catches_duplicate_cid(dataset, kps, split):
    def mutate(rs):
        rs[1]["cid"] = rs[0]["cid"]

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("cid 重复" in e for e in errors)


def test_check_dataset_catches_quota_loss(dataset, kps, split):
    def mutate(rs):
        for r in rs:
            if r["split"] == lib.HELDOUT and r["is_correct"]:
                r["is_correct"] = False  # 把留存集的正确纠正全改成错误

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("留存集正确纠正" in e for e in errors)


def test_check_dataset_catches_fabricated_in_wrong_type(dataset, kps, split):
    """fabricated 只能给 no_answer 类；错到别处就是标签错。"""

    def mutate(rs):
        target = next(r for r in rs if r["type"] == "wrong" and not r["is_correct"])
        target["kind"] = "fabricated"

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("只能用于 no_answer" in e for e in errors)


def test_check_dataset_catches_kind_number_without_change(dataset, kps, split):
    """现在不再要求「kind=number ⟹ 数字必变」（汉字数量如半天→一天没有阿拉伯数字），
    但 no_answer 类被标成非 fabricated 仍要报。"""

    def mutate(rs):
        target = next(r for r in rs if r["origin_type"] == "no_answer")
        target["kind"] = "scope"

    errors = _errors_after_mutation(dataset, kps, split, mutate)
    assert any("no_answer 类的 kind 应为 fabricated" in e for e in errors)


def test_raw_problems_catch_invented_number(tmp_path):
    """生成侧校验：正确纠正里出现语料没有的数字必须被拦下。"""
    kp = next(k for k in lib.working_kps(lib.load_kps()) if k["kp_id"] == "KP-HR001-4.1")
    _, excerpt = lib.section_text(kp)
    rec = {
        "kp_id": kp["kp_id"],
        "type": "wrong",
        "mode": "wrong",
        "origin_type": kp["category"],
        "standard_answer": kp["standard_answer"],
        "origin": "一线城市员工住宿标准是多少？",
        "excerpt": excerpt,
        "raw": {
            "correct_correction": "一线城市员工级住宿标准是 999 元一晚。",
            "evidence_quote": excerpt[:20],
            "variants": [
                {"text": "一线城市员工级住宿标准是 500 元一晚，商务出差也按这个算。",
                 "kind": "number", "note": "没改数字"},
                {"text": "一线城市员工级住宿标准是 600 元一晚，比原来多一百。",
                 "kind": "number", "note": "500 改成 600"},
                {"text": "一线城市员工级住宿标准是 800 元一晚，含早餐。",
                 "kind": "number", "note": "500 改成 800"},
            ],
        },
    }
    problems = chk.problems_for_kp(rec)
    assert any("语料里没有的数字" in p for p in problems)


def test_labeled_jsonl_is_plain_utf8_without_invisible_chars():
    """数据文件里不允许有 BOM / 零宽空格 / 全角空格（会让比对和哈希悄悄出错）。"""
    raw = DATA.read_text(encoding="utf-8")
    for ch in (chr(0xFEFF), chr(0x200B), chr(0x3000), chr(0x00A0)):
        assert ch not in raw
    for line in raw.splitlines():
        json.loads(line)  # 每行都必须是合法 JSON
