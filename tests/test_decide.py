"""Day 24 裁决层的单元测试：优先级顺序、policy 扫描、failed 不被吞掉、纯函数性。"""

from __future__ import annotations

import inspect

import pytest

from app.prereview import decide as decide_mod
from app.prereview.conflict import (
    CONFLICT_VERSION,
    STATUS_CONFLICT,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_POTENTIAL,
    ConflictResult,
)
from app.prereview.decide import Decision, Policy, decide, to_db_fields
from app.prereview.evidence import EvidenceResult


def conflict(status: str, n_contradicting: int = 0, verdicts: int = 3) -> ConflictResult:
    rows = [{"chunk_id": f"c{i}", "same_item": True, "content_relation": "一致或补充",
             "quote": "", "reason": "", "degraded": False} for i in range(verdicts)]
    return ConflictResult(
        status=status,
        verdicts=rows,
        contradicting=[{"chunk_id": "c1", "quote": "原文", "reason": "冲突"}] * n_contradicting,
        related_chunks=[f"c{i}" for i in range(verdicts)],
        reason="测试",
        version=CONFLICT_VERSION,
    )


def evidence(failures=None, passed=True) -> EvidenceResult:
    failures = failures or []
    return EvidenceResult(passed=passed, failures=failures)


def conflict_decide(policy: Policy = Policy(), **kwargs) -> Decision:
    return decide(conflict(**kwargs), None, policy)


# ---------------- 优先级 ----------------


def test_conflict_not_run_is_failed():
    assert decide(None, evidence()).status == "failed"


def test_conflict_failed_is_failed_not_pass():
    decision = decide(conflict(STATUS_FAILED), evidence())
    assert decision.status == "failed"
    assert decision.status not in ("pass", "flag")
    assert decision.rule_hits == ["failed"]


def test_no_documents_is_pass_not_block():
    """缺口类：没有可对照的文档 → 不适用，不能拦。"""
    decision = decide(conflict(STATUS_NONE, verdicts=0), evidence())
    assert decision.status == "pass"
    assert decision.rule_hits == ["N0"]


def test_integrity_failure_defaults_to_failed():
    ev = evidence([{"rule": "R1", "kind": "integrity", "why": "片段取不到正文"}], passed=False)
    decision = decide(conflict(STATUS_NONE), ev)
    assert decision.status == "failed"
    assert decision.rule_hits == ["R1"]


def test_integrity_failure_can_map_to_block():
    ev = evidence([{"rule": "R1", "kind": "integrity", "why": "x"}], passed=False)
    decision = decide(conflict(STATUS_NONE), ev, Policy(integrity_failure_to="block"))
    assert decision.status == "block"


def test_conflict_blocks():
    decision = conflict_decide(status=STATUS_CONFLICT, n_contradicting=2)
    assert decision.status == "block"
    assert decision.rule_hits == ["C1"]
    assert "2 处" in decision.reason


def test_min_contradictions_respected():
    one = conflict_decide(status=STATUS_CONFLICT, n_contradicting=1,
                          policy=Policy(min_contradictions=2))
    assert one.status == "flag", "没到门槛就降级为 flag，不能静默 pass"
    assert one.rule_hits == ["C2"]
    two = conflict_decide(status=STATUS_CONFLICT, n_contradicting=2,
                          policy=Policy(min_contradictions=2))
    assert two.status == "block"


def test_repeat_blocks():
    ev = evidence([{"rule": "R3", "why": "重复度 0.98"}], passed=False)
    decision = decide(conflict(STATUS_NONE), ev)
    assert decision.status == "block"
    assert decision.rule_hits == ["R3"]


def test_potential_maps_to_flag_by_default():
    decision = conflict_decide(status=STATUS_POTENTIAL)
    assert decision.status == "flag"
    assert decision.rule_hits == ["C2"]


@pytest.mark.parametrize("target", ["pass", "block", "flag"])
def test_potential_policy_is_configurable(target):
    decision = conflict_decide(status=STATUS_POTENTIAL, policy=Policy(potential_to=target))
    assert decision.status == target


def test_clean_case_is_pass():
    decision = conflict_decide(status=STATUS_NONE)
    assert decision.status == "pass"
    assert decision.rule_hits == []


def test_conflict_order_beats_repeat():
    """同时有矛盾和 R3 时按优先级报 C1 —— 指标归因才不会串。"""
    ev = evidence([{"rule": "R3", "why": "重复"}], passed=False)
    decision = decide(conflict(STATUS_CONFLICT, n_contradicting=1), ev)
    assert decision.status == "block"
    assert decision.rule_hits == ["C1"]


# ---------------- 落库映射 ----------------


def test_failed_maps_to_null_status_with_prefix():
    decision = Decision("failed", "预审未完成：LLM 超时", ["failed"], {})
    fields = to_db_fields(decision)
    assert fields["pre_review_status"] is None, "枚举没有 failed，只能落 NULL"
    assert fields["pre_review_reason"].startswith("预审未完成：")


@pytest.mark.parametrize("status", ["pass", "flag", "block"])
def test_normal_statuses_map_directly(status):
    fields = to_db_fields(Decision(status, "理由", [], {}))
    assert fields["pre_review_status"] == status
    assert fields["pre_review_reason"] == "理由"


# ---------------- 纯函数性（防止偷偷调模型或写库）----------------


def test_decide_module_has_no_llm_or_db_imports():
    source = inspect.getsource(decide_mod)
    for forbidden in ("app.llm", "app.db", "langchain", "requests", "sqlalchemy"):
        assert forbidden not in source, f"decide 必须是纯函数，不该依赖 {forbidden}"


def test_decide_is_deterministic_and_policy_scoped():
    c, ev = conflict(STATUS_CONFLICT, n_contradicting=1), evidence()
    a = decide(c, ev, Policy())
    b = decide(c, ev, Policy())
    assert (a.status, a.reason, a.rule_hits) == (b.status, b.reason, b.rule_hits)
    assert decide(c, ev, Policy(block_on_conflict=False)).status != "block"
