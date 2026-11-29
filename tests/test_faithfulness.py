"""Day 33：faithfulness 汇总。

只测聚合，不调 RAGAS（打分要外部 API，单测里不碰）。要守住的是：
**缺失分数不能当 0 分算**——缺口类常常没有上下文、打分跳过，若混成 0 会把缺口类的均值压低，
恰好影响「五组对比」的读法。
"""

from experiments.eval_faithfulness import summarize_scores


def rec(group, type_, outcome, score):
    return {"group": group, "type": type_, "outcome": outcome, "faithfulness": score}


def test_mean_and_median_exclude_missing():
    records = [
        rec("A", "answerable", "correct", 1.0),
        rec("A", "answerable", "correct", 0.8),
        rec("A", "gap", "refused", None),      # 打分跳过
        rec("A", "gap", "refused", 0.5),
    ]
    s = summarize_scores(records)["A"]
    assert (s["total"], s["scored"], s["failed"]) == (4, 3, 1)
    assert s["all"]["mean"] == 0.7667   # (1.0 + 0.8 + 0.5)/3，不是 /4
    assert s["all"]["median"] == 0.8
    assert s["by_type"]["gap"]["mean"] == 0.5   # 只有一条有效
    assert s["by_type"]["gap"]["n"] == 1


def test_group_isolation_and_empty_categories():
    records = [
        rec("A", "answerable", "correct", 0.9),
        rec("C", "gap", "correct", 0.4),
        rec("C", "gap", "wrong", 0.2),
    ]
    summary = summarize_scores(records)
    assert summary["A"]["all"]["mean"] == 0.9
    assert summary["C"]["by_type"]["gap"]["mean"] == 0.3
    assert summary["C"]["by_type"]["outdated"]["n"] == 0
    assert summary["C"]["by_type"]["outdated"]["mean"] is None
    assert summary["C"]["by_outcome"]["correct"]["mean"] == 0.4
    assert summary["C"]["by_outcome"]["wrong"]["mean"] == 0.2


def test_all_missing_group_does_not_crash():
    s = summarize_scores([rec("D", "gap", "refused", None)])["D"]
    assert s["scored"] == 0
    assert s["all"]["mean"] is None
    assert s["by_type"]["gap"]["mean"] is None
