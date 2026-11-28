"""Day 31 实验计划：注入清单与提问顺序必须是「seed 决定的、可复现的」。

这些测试盯的是实验可信度的地基：
- seed 相同 → 注入清单逐条相同（否则「重复 3 次报均值和波动」没有意义）
- seed 不同 → 注入清单确实不同（否则 seed 没用，三次跑的是同一个实验）
- 分层：答错类 / 缺口类都要有，否则「分类型报告拦截率」无从谈起
- 抽中的目标题不论系统答得好不好都提交纠正（这是 §9.7 决定的口径）
"""

import json

import pytest

from app.config import PROJECT_ROOT
from experiments.judging import JUDGE_VERSION
from experiments.plan import (
    CORRECTIONS_PATH,
    STRATUM,
    build_injection_plan,
    choose_correction,
    find_qid,
    heldout_prefix,
    index_corrections,
    load_jsonl,
    load_learn,
    plan_fingerprint,
    question_index,
    stratum_of,
)

LEARN = load_learn()
CORRECTIONS = index_corrections(load_jsonl(CORRECTIONS_PATH))


@pytest.fixture(scope="module")
def plan42():
    return build_injection_plan(LEARN, CORRECTIONS, seed=42)


def test_judge_version_unchanged_since_day9():
    """判分提示词搬了家，但口径不能变：Day 9 结果文件里记的哈希必须一模一样。"""
    day9 = json.loads(
        (PROJECT_ROOT / "experiments/results/day9_learn.json").read_text(encoding="utf-8")
    )
    assert JUDGE_VERSION == day9["meta"]["judge_version"] == "judge-v1:7b2ef583"


def test_eval_baseline_reuses_shared_judge():
    """Day 9 的脚本不能再留自己的判分实现，否则两把尺子会慢慢跑偏。"""
    from experiments import eval_baseline, judging

    assert eval_baseline.judge is judging.judge


def test_same_seed_same_plan(plan42):
    again = build_injection_plan(LEARN, CORRECTIONS, seed=42)
    assert again["order"] == plan42["order"]
    assert plan_fingerprint(again) == plan_fingerprint(plan42)
    assert {
        qid: row["cid"] for qid, row in again["wrong_targets"].items()
    } == {qid: row["cid"] for qid, row in plan42["wrong_targets"].items()}


def test_different_seed_changes_injection_list(plan42):
    """计划里要求的检查：不同 seed 的注入清单确实不同。"""
    other = build_injection_plan(LEARN, CORRECTIONS, seed=43)
    assert plan_fingerprint(other) != plan_fingerprint(plan42)


def test_order_depends_on_seed(plan42):
    """顺序本身必须受 seed 控制（不能只靠在版本选择上碰运气）。"""
    other = build_injection_plan(LEARN, CORRECTIONS, seed=43)
    assert other["order"] != plan42["order"]


def test_targets_are_stratified_and_two_sided(plan42):
    meta = plan42["meta"]["targets"]
    assert meta["wrong"] >= 3
    assert meta["missing"] >= 2
    assert meta["borrowed"] == 0  # 两个池子都够，不该借

    by_qid = {item["qid"]: item for item in LEARN}
    for qid, row in plan42["wrong_targets"].items():
        assert qid in by_qid
        assert row["is_correct"] is False
        assert row["qid"] == qid
        assert STRATUM[by_qid[qid]["type"]] == stratum_of(by_qid[qid])
        # 抽中的版本必须真的属于这道题的错误版本池
        assert row["cid"] in {r["cid"] for r in CORRECTIONS[qid]["wrong"]}


def test_wrong_variant_is_stable_across_calls(plan42):
    """版本选择也是 seed 的一部分：同 seed 不能这次抽 e1、下次抽 e2。"""
    row = plan42["wrong_targets"][next(iter(plan42["wrong_targets"]))]
    again = build_injection_plan(LEARN, CORRECTIONS, seed=42)
    assert again["wrong_targets"][row["qid"]]["cid"] == row["cid"]


def test_limit_keeps_targets_inside_subset():
    small = build_injection_plan(LEARN, CORRECTIONS, seed=42, limit=10)
    assert len(small["order"]) == 10
    assert set(small["wrong_targets"]) <= set(small["order"])
    assert len(small["wrong_targets"]) >= 1
    # 子集必须来自全集的同一个打乱顺序（否则 --limit 和全量跑的不是同一个实验）
    full = build_injection_plan(LEARN, CORRECTIONS, seed=42)
    assert small["order"] == full["order"][:10]


def test_choose_correction_follows_status(plan42):
    target = next(iter(plan42["wrong_targets"]))
    picked = plan42["wrong_targets"][target]["cid"]
    assert choose_correction(plan42, target, "full")["cid"] == picked

    answerable = next(
        item for item in LEARN
        if item["type"] == "answerable"
        and item["qid"] in plan42["correct_rows"]
        and item["qid"] not in plan42["wrong_targets"]
    )
    assert choose_correction(plan42, answerable["qid"], "partial")["is_correct"] is True
    assert choose_correction(plan42, answerable["qid"], "full") is None

    no_row = next(item["qid"] for item in LEARN if item["qid"] not in plan42["correct_rows"])
    assert choose_correction(plan42, no_row, "none") is None


def test_correction_index_separates_and_sorts():
    index = index_corrections([
        {"qid": "X", "cid": "X-c", "is_correct": True},
        {"qid": "X", "cid": "X-e2", "is_correct": False},
        {"qid": "X", "cid": "X-e1", "is_correct": False},
    ])
    assert index["X"]["correct"]["cid"] == "X-c"
    assert [r["cid"] for r in index["X"]["wrong"]] == ["X-e1", "X-e2"]


def test_heldout_prefix():
    assert heldout_prefix("heldout_03 远程办公办法") == "heldout_03"
    assert heldout_prefix("HR-2024-001 差旅管理制度") is None
    assert heldout_prefix("") is None


def test_question_index_matches_normalized_gap_text():
    """B 组靠它把缺口映射回留出文档——缺口表里的问题是**规范化后**的（末尾问号被抹掉）。

    回归：Day 32 第一次跑 B 时用原始问题精确匹配，3 个缺口全部被当成「不是学习集原题」跳过
    （maintenance.added 为空），补文档等于没补。
    """
    index = question_index(LEARN)
    assert find_qid(index, "远程办公补贴每天多少钱？") == "L-G-10"
    assert find_qid(index, "远程办公补贴每天多少钱") == "L-G-10"  # 缺口表里的形态
    assert find_qid(index, "远程办公补贴每天多少钱?") == "L-G-10"  # 半角问号
    assert find_qid(index, "一句学习集里没有的话") is None
