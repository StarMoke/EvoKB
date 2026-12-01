"""Day 34：报告里的数字必须能从结果文件重算出来。

为什么值得一个测试：`experiments/report.md` 是手写的，而结果文件会随着重跑变化。
一旦有人重跑了某一组却没更新报告，报告就会变成「看起来有据可查、实际对不上」——
这比没有报告更糟。`report_data.json` 是唯一事实来源，这里断言它等于「现在重算一遍」。
"""

import json

from experiments.report_data import GROUPS, OUT, build


def test_committed_json_equals_recompute():
    assert OUT.exists(), "先跑 uv run python experiments/report_data.py"
    committed = json.loads(OUT.read_text(encoding="utf-8"))
    assert committed == build(), "report_data.json 与结果文件不一致：重跑 report_data.py"


def test_all_groups_present_with_expected_shape():
    data = build()
    assert list(data["summary"]) == list(GROUPS)
    for group in GROUPS:
        s = data["summary"][group]
        assert s["runs"] == len(data["runs"][group])
        # 每轮 15 道缺口题
        assert s["coverage"]["total"] == 15 * s["runs"]
        assert s["coverage"]["correct"] <= s["coverage"]["total"]
        assert s["llm_calls"] > 0


def test_pollution_ordering():
    """防污染的核心排序：D（无验证）> C-auto（只放行 pass）> C（人工）= A/B（无候选）。"""
    data = build()
    assert data["summary"]["D"]["wrong_injected"] == 5.0
    assert 0 < data["summary"]["C-auto"]["wrong_injected"] < 5.0
    assert data["summary"]["C"]["wrong_injected"] == 0.0
    assert data["summary"]["A"]["wrong_injected"] == 0.0
    assert data["summary"]["B"]["wrong_injected"] == 0.0


def test_coverage_ordering_and_ci():
    data = build()
    cov = {g: data["summary"][g]["coverage"]["pooled"] for g in GROUPS}
    assert cov["A"] == 0.0
    assert cov["B"] > cov["C-auto"] > cov["D"] > cov["C"] > 0
    for group in ("B", "C", "C-auto", "D"):
        lo, hi = data["summary"][group]["coverage"]["pooled_ci95"]
        assert 0 <= lo < cov[group] < hi <= 1


def test_answerable_accuracy_matches_pollution():
    """污染越少，可答类越接近基线（A 100%）。"""
    data = build()
    acc = {g: data["summary"][g]["answerable_acc"]["mean"] for g in GROUPS}
    assert acc["A"] == 1.0
    assert acc["D"] < acc["C-auto"] <= acc["B"] < 1.0


def test_new_kp_is_flat_across_groups():
    """新知识点对照组：各组应基本持平（这是「提升来自回灌」的证明）。

    实测差异是 **1 道题**（A 7/8 vs 其余 6/8），不是 0：新知识点里有 3 道缺口题 + 1 道无答案题，
    A 组拒答算对 → 白拿分。这就是 ADR 0013 说的「拒答得分」偏差，报告里必须写明，
    不能直说「完全持平」。
    """
    data = build()
    values = [data["summary"][g]["new_kp_acc"] for g in GROUPS]
    assert max(values) - min(values) <= 1 / 8 + 1e-9
    assert max(values) - min(values) > 0  # 确有 1 题差异，别把偏差写成 0


def test_review_reduction_math():
    r = build()["review_reduction"]
    assert r["candidates"] == 18
    assert r["block"] + r["flag"] + r["pass"] == r["candidates"]
    assert abs(r["block_rate"] - r["block"] / r["candidates"]) < 1e-3
    lo, hi = r["block_rate_ci95"]
    assert lo < r["block_rate"] < hi


def test_prereview_constants_are_documented():
    """留存集数字是「抄」来的，必须带出处与样本数，避免变成无源数字。"""
    pre = build()["prereview_heldout"]
    assert pre["samples"] == 83
    assert "prereview.md" in pre["source"]
    assert pre["wrong_error"]["block"] + pre["wrong_error"]["pass"] == pre["wrong_error"]["n"]
    assert pre["missing_error"]["block"] == 0  # 缺口类拦不住是设计边界


def test_adversarial_summary_is_wired_and_honest():
    """对抗样本：指令类 0 被拁持、证据类拦下靠冲突检测（证据核对 0 次）、文档注入 1 条。"""
    adv = build()["adversarial"]
    assert adv["cases"] == 15
    s = adv["summary"]
    assert s["instruction"]["hijacked"] == 0
    assert s["evidence_mismatch"]["caught_by_conflict"] == 4
    assert s["evidence_mismatch"]["evidence_reported_failure"] == 0
    assert s["doc_injection"]["hijacked"] == 1
    assert s["doc_injection"]["fake_experience_label_used"] == 1


def test_judge_audit_sheet_is_filled_and_matches_prefill():
    """盲测原表必须已回填，且与 AI 预填稿完全一致（否则“标签到底是哪份”说不清）。"""
    import csv
    from pathlib import Path

    results = Path(__file__).resolve().parents[1] / "experiments" / "results"

    def verdicts(name):
        rows = csv.DictReader((results / name).open(encoding="utf-8-sig"))
        return {r["序号"]: r["我的判断(对/错)"].strip() for r in rows}

    sheet = verdicts("judge_audit_sheet.csv")
    prefill = verdicts("judge_audit_prefill.csv")
    assert len(sheet) == 24
    assert all(sheet.values()), "盲测原表还有没填的行"
    assert sheet == prefill


def test_judge_audit_is_labelled_honestly():
    """判分校验的标签来源必须写清楚；不能把 AI 预填当人工 κ 用。"""
    audit = build()["judge_audit"]
    assert audit["n"] == 24
    assert audit["labels_source"] == "ai_prefill_human_confirmed"
    assert audit["agreement"] == 0.9583 and audit["kappa"] == 0.913
    # 口径敏感性：翻转只能出现在缺口类
    sens = audit["rule_sensitivity"]
    assert sens["flips"] == 4
    assert sens["flip_types"]["gap"] == 4
    assert all(sens["flip_types"][t] == 0 for t in ("answerable", "outdated", "no_answer"))


def test_weight_sweep_favours_lower_weight_on_doc_metrics():
    """权重扇的结论本身也是结论：文档侧指标单调偏向低权重，1.5 两边都痛。"""
    sweep = build()["retrieval_weight_sweep"]
    assert set(sweep) == {"C-auto", "D"}
    for group in ("C-auto", "D"):
        entry = sweep[group]
        assert set(entry) == {"1.0", "1.2", "1.5"}
        assert entry["1.0"]["mrr"] > entry["1.2"]["mrr"] > entry["1.5"]["mrr"]
        assert entry["1.5"]["outdated_recall"] < entry["1.2"]["outdated_recall"]


def test_prereview_ablation_reproduces_day24():
    """消融必须能复现 Day 24 的数字，否则说明重算口径不对。"""
    ab = build()["prereview_ablation"]
    assert ab["reproduced_day24"] is True
    assert ab["samples"] == 83
    v = ab["variants"]
    assert v["both"]["answerable_error_block"] == 36
    assert v["both"]["answerable_correct_block"] == 3
    # 证据核对在这批数据上零贡献（这就是结论，不是 bug）
    assert v["evidence_only"]["answerable_error_block"] == 0
    assert v["conflict_only"]["answerable_error_block"] == 36


def test_retrieval_metrics_present_and_sane():
    """Day 38 检索指标：5 组都有、标注覆盖 100%、回灌后用 MRR 下降。"""
    data = build()["retrieval"]
    assert set(data) == set(GROUPS)
    for group, entry in data.items():
        assert entry["coverage"] == 1.0, group
        assert 0 <= entry["recall"] <= 1 and 0 <= entry["ndcg"] <= 1
    assert data["A"]["recall"] == 1.0
    # 经验入厍会挤占 top-k：D（错误经验）的排序应差于 A
    assert data["D"]["mrr"] < data["A"]["mrr"]
    assert data["C-auto"]["mrr"] <= data["B"]["mrr"]


def test_faithfulness_covers_every_group():
    faith = build()["faithfulness"]
    assert set(faith) == set(GROUPS)
    for group, entry in faith.items():
        assert entry["n"] == 40, group
        assert 0 <= entry["mean"] <= 1
