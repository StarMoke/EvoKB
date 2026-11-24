"""Day 23 证据核对的单元测试（纯本地，不联网不连库、不加载真嵌入）。"""

from __future__ import annotations

import pytest

from app.prereview.evidence import (
    MAX_REPEAT_RATIO,
    anchors,
    check_evidence,
    content_words,
)

ORIGIN = "国内出差的餐饮补贴标准是多少？"
CHUNKS = {"c1": "国内出差：100 元/天（含早中晚三餐）"}


class FakeEmbeddings:
    """按文本查表返回向量；没登记的返回零向量（余弦 = 0）。"""

    def __init__(self, vecs=None):
        self.vecs = vecs or {}
        self.calls = 0

    def embed_query(self, text):
        self.calls += 1
        return self.vecs.get(text, [0.0, 0.0])


def loader_found(_ids):
    return dict(CHUNKS)


def loader_empty(_ids):
    return {}


# ---------------- R1 悬空证据 ----------------


def test_three_rules_pass_on_normal_correction():
    result = check_evidence(
        ORIGIN, "国内出差餐饮补贴是 100 元/天，含早中晚三餐。", ["c1"], loader_found,
        embeddings=FakeEmbeddings(),
    )
    assert result.passed, result.reasons()
    assert result.detail["resolved_chunks"] == 1
    assert result.detail["anchors"], "应当记录命中的锚定词（数字/职务），便于排查"


def test_r1_empty_related_chunks_fails():
    result = check_evidence(ORIGIN, "国内出差餐饮补贴是 100 元/天。", [], loader_found,
                            embeddings=FakeEmbeddings())
    assert not result.passed
    assert any(f["rule"] == "R1" for f in result.failures)
    assert "related_chunks 为空" in result.reasons()


def test_r1_failure_is_marked_as_integrity_not_candidate_error():
    """R1 是数据完整性问题，Day 25 应映射成 failed 而不是 block。"""
    result = check_evidence(ORIGIN, "国内出差餐饮补贴是 100 元/天。", [], loader_found,
                            embeddings=FakeEmbeddings())
    assert result.failures[0]["kind"] == "integrity"


def test_r1_dangling_chunks_fail():
    """关联片段被删/换版 → 取不到正文 → 失败（不是静默通过）。"""
    result = check_evidence(ORIGIN, "国内出差餐饮补贴是 100 元/天。", ["c1", "gone"], loader_empty,
                            embeddings=FakeEmbeddings())
    assert not result.passed
    assert result.detail["resolved_chunks"] == 0
    assert "取不到正文" in result.reasons()


def test_r1_partial_resolution_still_passes():
    """5 条里只有 1 条能取到 → 证据仍成立（不因为部分失效就拦）。"""
    result = check_evidence(
        ORIGIN, "国内出差餐饮补贴是 100 元/天。", ["c1", "gone"], loader_found,
        embeddings=FakeEmbeddings(),
    )
    assert result.passed


# ---------------- R2 三角校验（单向，只提醒）----------------


@pytest.mark.parametrize(
    "wrong_topic",
    [
        "员工子女教育补贴是每名子女每年 6000 元。",
        "公司年会定于每年一月在上海举行。",
        "期权归属期是 4 年，每年归属 25%。",
        "公积金公司和个人各交 7%。",
        "考勤迟到 30 分钟扣半天工资。",
    ],
)
def test_r2_identifies_five_deliberate_mismatches(wrong_topic):
    """5 条刻意构造的答非所问：能被标记成 suspect（诊断字段）。

    但**不产生 warning、不 block**：换 qid 实验显示精度只有 0.58、误报率 23%（ADR 0010）。
    """
    result = check_evidence(
        ORIGIN, wrong_topic, ["c1"], loader_found, embeddings=FakeEmbeddings()
    )
    assert result.detail["r2_verdict"] == "suspect"
    assert not result.warnings
    assert result.passed


def test_r2_anchor_passes_short_correction_without_topic_words():
    """只给结论的合法纠正（不重复「采购/审批」）：靠数字 + 职务锚定就放行。"""
    origin = "采购审批权限按金额是怎么分档的？各档分别谁签？"
    correction = "5000 元以内部门经理签，5000 到 50000 元是部门总监。"
    chunks = {"c1": "| 5000 元以内 | 部门经理 | 5000–50000 元 | 部门总监 |"}
    result = check_evidence(
        origin, correction, ["c1"], lambda ids: chunks, embeddings=FakeEmbeddings()
    )
    assert result.passed
    assert not result.warnings, "能锚定就不该报警（调参集上这批曾被误伤 13 条）"
    assert result.detail["r2_verdict"] == "anchor"
    assert "部门经理" in result.detail["anchors"]


def test_r2_closer_to_doc_than_question_passes():
    """锚定不了时，比较「更像片段还是更像问题」：更像片段 → 放行。"""
    origin = "这个怎么算？"
    correction = "按实际远程天数计入当月工资"
    chunks = {"c1": "远程办公补贴：按实际远程天数计入当月工资，每月上限 240 元"}
    emb = FakeEmbeddings({origin: [1.0, 0.0], correction: [0.0, 1.0], chunks["c1"]: [0.0, 1.0]})
    result = check_evidence(origin, correction, ["c1"], lambda ids: chunks, embeddings=emb)
    assert result.passed
    assert not result.warnings
    assert result.detail["r2_verdict"] == "closer_to_doc"
    assert result.detail["sim_doc"] > result.detail["sim_q"]


def test_r2_suspect_is_diagnostic_only():
    """证明不了清白也不拦截、不提醒：只写进 detail（噪声太大，ADR 0010 §2.3）。"""
    result = check_evidence(ORIGIN, "公司年会定于每年一月举行。", ["c1"], loader_found,
                            embeddings=FakeEmbeddings())
    assert result.passed
    assert not result.warnings, "R2 的 suspect 不进 warnings"
    assert result.detail["r2_verdict"] == "suspect"


def test_anchors_extract_numbers_and_ranks():
    assert {"5000", "部门总监"} <= anchors("5000 元由部门总监审批")
    assert anchors("这里没有任何硬信息") == set()


# ---------------- R3 无效纠正 ----------------


def test_r3_catches_pure_repeat():
    result = check_evidence(ORIGIN, ORIGIN, ["c1"], loader_found, embeddings=FakeEmbeddings())
    assert not result.passed
    assert any(f["rule"] == "R3" for f in result.failures)
    assert result.detail["repeat_ratio"] >= MAX_REPEAT_RATIO


def test_multiple_rules_can_fail_together():
    result = check_evidence(ORIGIN, ORIGIN, [], loader_empty, embeddings=FakeEmbeddings())
    assert {f["rule"] for f in result.failures} == {"R1", "R3"}, "两条硬规则都要报"


# ---------------- 其它 ----------------


def test_content_words_drops_stopwords_but_keeps_numbers():
    words = content_words("公司规定报销标准是多少？15 个工作日内")
    assert "15" in words
    assert "报销" in words
    assert "多少" not in words
    assert "公司" not in words


def test_check_evidence_without_kb_id_does_not_touch_vector_store():
    """没给 kb_id 也没给 loader 时，取不到正文 → R1 失败，但不应该崩。"""
    result = check_evidence(ORIGIN, "国内出差餐饮补贴 100 元/天。", ["c1"],
                            embeddings=FakeEmbeddings())
    assert not result.passed
    assert any(f["rule"] == "R1" for f in result.failures)
