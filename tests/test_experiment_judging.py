"""Day 32 判分口径：judge-v2（gap 允许「拒答」或「与标准答案一致」）。

为什么值得单独测：D32 的核心结论全部依赖「判对/判错」这件事。v1 的 gap 规则会把
「补文档后答对」判成编造（实测 B 组 150 元/天 被判错），一旦口径回退，五组对比直接反号，
而实验照样跑得完、文件照样生成——只能靠测试锁住。
"""

import json

from experiments import judging

ITEM = {"type": "gap", "question": "远程办公补贴每天多少钱？", "standard_answer": "30 元/天"}
OK = '{"correct": true, "missing_facts": [], "reason": "ok"}'


class FakeLLM:
    """只记录 prompt、固定返回判对；不打网络。"""

    def __init__(self, content: str = OK) -> None:
        self.prompts: list[str] = []
        self._content = content

    def invoke(self, prompt):  # noqa: ANN001
        self.prompts.append(prompt)
        content = self._content

        class Resp:
            pass

        resp = Resp()
        resp.content = content
        return resp


def test_v1_version_unchanged():
    assert judging.JUDGE_VERSION == "judge-v1:7b2ef583"


def test_v2_is_a_separate_ruler():
    assert judging.EXPERIMENT_JUDGE_VERSION.startswith("judge-v2:")
    assert judging.EXPERIMENT_JUDGE_VERSION != judging.JUDGE_VERSION
    # 同一个版本号必须可复现（不能带随机/时间）
    assert judging.compute_judge_version(
        label=judging.EXPERIMENT_JUDGE_LABEL, rules=judging.TYPE_RULES_V2
    ) == judging.EXPERIMENT_JUDGE_VERSION


def test_v2_only_changes_the_gap_rule():
    """answerable / outdated / no_answer 必须与 v1 一字不差，否则两把尺子的差别就说不清了。"""
    assert judging.TYPE_RULES_V2["gap"] != judging.TYPE_RULES["gap"]
    for cat in ("answerable", "outdated", "no_answer"):
        assert judging.TYPE_RULES_V2[cat] == judging.TYPE_RULES[cat], cat


def test_v2_gap_rule_accepts_both_ways():
    desc, rule = judging.TYPE_RULES_V2["gap"]
    text = desc + rule
    assert "无法回答" in text          # ① 明确拒答仍算对
    assert "标准答案" in text and "一致" in text  # ② 与标准答案一致也算对
    assert "不一致" in text            # ③ 与标准不一致才算错
    assert "编造" in text              # 不能因为「本来是缺口题」就把新知识判成编造


def test_v1_and_v2_produce_different_gap_prompts():
    v1, v2 = FakeLLM(), FakeLLM()
    judging.judge(v1, ITEM, "30 元/天")
    judging.judge_for_experiment(v2, ITEM, "30 元/天")
    assert "必须" in v1.prompts[0] or "编造" in v1.prompts[0]
    assert "编造" in v1.prompts[0]
    assert "无法回答" in v2.prompts[0]
    assert v1.prompts[0] != v2.prompts[0]


def test_non_gap_prompts_identical_between_versions():
    answerable = {"type": "answerable", "question": "住宿标准？", "standard_answer": "500 元"}
    v1, v2 = FakeLLM(), FakeLLM()
    judging.judge(v1, answerable, "500 元")
    judging.judge_for_experiment(v2, answerable, "500 元")
    assert v1.prompts[0] == v2.prompts[0]


def test_classify_outcome():
    assert judging.classify_outcome(True, "full") == "correct"
    assert judging.classify_outcome(True, "none") == "refused"
    assert judging.classify_outcome(True, "partial") == "refused"
    assert judging.classify_outcome(False, "full") == "wrong"
    assert judging.classify_outcome(None, "none") == "unjudged"


def _record(qid, cat, status, correct, outcome=None):
    rec = {
        "qid": qid,
        "type": cat,
        "variant": "same_kp",
        "answer_status": status,
        "judge": {"correct": correct, "reason": ""},
    }
    if outcome is not None:
        rec["outcome"] = outcome
    return rec


def test_summarize_reports_outcome_and_coverage():
    records = [
        _record("G1", "gap", "none", True),      # 拒答：算对，但不算覆盖
        _record("G2", "gap", "full", True),      # 真答对：算覆盖
        _record("G3", "gap", "full", False),     # 答错（编造/污染）
        _record("G4", "gap", "none", None),      # 判分失败：不猜，不计入准确率
        _record("A1", "answerable", "full", True),
        _record("A2", "answerable", "none", True),  # 可答类被误判成缺口
    ]
    summary = judging.summarize(records)

    assert summary["gap"]["outcome"] == {"refused": 1, "correct": 1, "wrong": 1, "unjudged": 1}
    assert summary["coverage_gap"] == {
        "total": 4,
        "answered_correctly": 1,
        "rate": 0.25,
        "rate_95ci": summary["coverage_gap"]["rate_95ci"],
    }
    # 拒答在 accuracy 里仍算对（这是设计），但 coverage 只认「真答对」
    assert summary["gap"]["accuracy"] == round(2 / 3, 4)
    assert summary["overall"]["judged"] == 5
    assert summary["answerable"]["misjudged_as_gap"]["count"] == 1


def test_summarize_accepts_records_without_outcome_field():
    """Day 9 的旧结果文件没有 outcome 字段，统计时要能现算。"""
    summary = judging.summarize([_record("G1", "gap", "full", True)])
    assert summary["coverage_gap"]["answered_correctly"] == 1
    assert json.loads(json.dumps(summary))["gap"]["outcome"]["correct"] == 1