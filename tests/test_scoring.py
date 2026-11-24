"""Day 23 RAGAS 打分的单元测试（不联网：指标对象整体替换成假对象）。"""

from __future__ import annotations

import pytest

from app.prereview import scoring


class FakeMetric:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error
        self.calls = []

    async def ascore(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error

        class _Result:
            pass

        result = _Result()
        result.value = self.value
        return result


@pytest.fixture
def fake_metrics(monkeypatch):
    faith = FakeMetric(value=0.75)
    relevancy = FakeMetric(value=0.4)
    monkeypatch.setattr(
        scoring, "get_metrics", lambda: {"faithfulness": faith, "answer_relevancy": relevancy}
    )
    return faith, relevancy


def test_scores_both_metrics(fake_metrics):
    faith, relevancy = fake_metrics
    result = scoring.score_candidate_sync("问题", "答复", ["上下文一"])
    assert result["faithfulness"] == 0.75
    assert result["answer_relevancy"] == 0.4
    assert result["error"] is None
    assert faith.calls[0]["retrieved_contexts"] == ["上下文一"]
    assert relevancy.calls[0]["user_input"] == "问题"


def test_no_contexts_skips_faithfulness_only(fake_metrics):
    faith, _ = fake_metrics
    result = scoring.score_candidate_sync("问题", "答复", [])
    assert result["faithfulness"] is None
    assert result["answer_relevancy"] == 0.4
    assert "没有上下文" in result["error"]
    assert faith.calls == [], "没上下文就不该调用 faithfulness"


def test_metric_error_does_not_raise(fake_metrics, monkeypatch):
    faith, relevancy = fake_metrics
    faith.error = RuntimeError("模型超时")
    result = scoring.score_candidate_sync("问题", "答复", ["上下文"])
    assert result["faithfulness"] is None
    assert result["answer_relevancy"] == 0.4
    assert "模型超时" in result["error"]


def test_blank_contexts_are_dropped(fake_metrics):
    faith, _ = fake_metrics
    scoring.score_candidate_sync("问题", "答复", ["  ", ""])
    assert faith.calls == []


def test_ranking_key_puts_high_faithfulness_first_and_missing_last():
    high = {scoring.METRIC_FAITHFULNESS: 0.9, scoring.METRIC_ANSWER_RELEVANCY: 0.5}
    low = {scoring.METRIC_FAITHFULNESS: 0.2, scoring.METRIC_ANSWER_RELEVANCY: 0.5}
    missing = {scoring.METRIC_FAITHFULNESS: None, scoring.METRIC_ANSWER_RELEVANCY: 0.99}
    ordered = sorted([low, missing, high], key=scoring.ranking_key)
    assert ordered[0] is high
    assert ordered[1] is low
    assert ordered[-1] is missing, "没打分的沉底，不能靠 relevancy 冒到前面"


def test_build_evaluation_rows_skips_missing_scores():
    rows = scoring.build_evaluation_rows(
        "exp-1", {scoring.METRIC_FAITHFULNESS: 0.8, scoring.METRIC_ANSWER_RELEVANCY: None}
    )
    assert len(rows) == 1, "没分数不写行：宁缺勿造假分"
    assert rows[0] == {
        "target_type": "experience",
        "target_id": "exp-1",
        "metric": "faithfulness",
        "score": 0.8,
        "tool": "ragas",
    }


def test_build_evaluation_rows_keeps_zero_scores():
    """0 分是真实分数，不能和「没打分」混在一起。"""
    rows = scoring.build_evaluation_rows(
        "exp-1", {scoring.METRIC_FAITHFULNESS: 0.0, scoring.METRIC_ANSWER_RELEVANCY: 0.0}
    )
    assert len(rows) == 2
