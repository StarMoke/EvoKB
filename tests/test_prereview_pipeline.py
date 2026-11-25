"""Day 25 预审总装的测试：异常隔离、failed 落位、缺口类 pass、manual 路径。

设计原则：**只测本模块的编排逻辑**，冲突检测/证据核对/裁决的细节由
test_conflict / test_evidence / test_decide 各自负责。
所以这里全部注入假 `ConflictResult` + `chunk_loader`，不调 LLM、不连向量库。

变异锁（删掉对应实现必须让这里变红）：
- `failed → NULL` 改成 `failed → pass`  → test_failed_conflict_is_not_pass
- 去掉 `run_pre_review` 的 try/except    → test_exception_is_isolated
- 删掉 block 过滤                        → tests/test_review_list.py 的那条（列表层）
"""

from __future__ import annotations

from typing import Any, Dict, List

from app.prereview.conflict import (
    STATUS_CONFLICT,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_POTENTIAL,
    ConflictResult,
)
from app.prereview.pipeline import (
    EVIDENCE_VERSION,
    build_detail,
    policy_version,
    run_pre_review,
)

CHUNKS: List[Dict[str, Any]] = [
    {"chunk_id": "c1", "content": "年假 5 天", "header_path": "第3章",
     "document_id": "d1", "similarity": 0.9},
    {"chunk_id": "c2", "content": "病假 10 天", "header_path": "第4章",
     "document_id": "d1", "similarity": 0.8},
]


def conflict_result(
    status: str,
    *,
    n_contradicting: int = 0,
    verdicts: int = 2,
    reason: str = "测试用",
) -> ConflictResult:
    rows = [
        {"chunk_id": f"c{i + 1}", "same_item": True, "content_relation": "一致或补充",
         "quote": "", "reason": "", "degraded": False}
        for i in range(verdicts)
    ]
    contradicting = [
        {"chunk_id": "c1", "quote": "年假 5 天", "reason": "候选写 10 天"}
        for _ in range(n_contradicting)
    ]
    return ConflictResult(
        status=status,
        verdicts=rows,
        contradicting=contradicting,
        related_chunks=[f"c{i + 1}" for i in range(verdicts)],
        reason=reason,
        version="conflict-v1:test",
    )


def fake_loader(ids) -> Dict[str, str]:
    return {cid: "年假 5 天" for cid in ids}


def review(
    conflict: ConflictResult,
    *,
    question: str = "年假有几天？",
    user_input: str = "年假应该是 10 天",
    related_chunks: List[str] | None = None,
    content: str = "年假 10 天",
) -> Dict[str, Any]:
    _decision, detail = run_pre_review(
        "年假天数",
        "全员",
        content,
        kb_id="kb-test",
        user_input=user_input,
        question=question,
        related_chunks=["c1", "c2"] if related_chunks is None else related_chunks,
        conflict=conflict,
        chunks=CHUNKS,
        chunk_loader=fake_loader,
    )
    return detail


# ---------------- 6 条必须 ----------------


def test_conflict_becomes_block():
    """① 明确矛盾 → block，明细里带矛盾原文（审核台要显示它）。"""
    detail = review(conflict_result(STATUS_CONFLICT, n_contradicting=1))

    assert detail["status"] == "block"
    assert detail["rule_hits"] == ["C1"]
    assert detail["to_db"]["pre_review_status"] == "block"
    assert detail["contradicting"][0]["chunk_id"] == "c1"
    assert detail["contradicting"][0]["quote"] == "年假 5 天"


def test_potential_becomes_flag():
    """② 潜在矛盾 → flag（人工重点看），不是 block。"""
    detail = review(conflict_result(STATUS_POTENTIAL, reason="无法换算"))

    assert detail["status"] == "flag"
    assert detail["to_db"]["pre_review_status"] == "flag"
    assert "潜在矛盾" in detail["reason"]


def test_failed_conflict_is_not_pass():
    """③ 冲突检测 failed → 落库 NULL + 「预审未完成」前缀，**且绝不能是 pass**。

    变异锁：把 to_db_fields 的 failed 分支改成 pass，这条必红。
    """
    detail = review(conflict_result(STATUS_FAILED, verdicts=0, reason="调用失败（3 次）"))

    assert detail["status"] == "failed"
    assert detail["status"] != "pass"
    assert detail["to_db"]["pre_review_status"] is None      # 不是 flag、不是 pass
    assert detail["to_db"]["pre_review_status"] != "pass"
    assert detail["reason"].startswith("预审未完成")


def test_exception_is_isolated(monkeypatch):
    """④ 编排阶段任何异常都不外抛 → 退化成 failed（候选照样能落库）。

    变异锁：去掉 run_pre_review 的 try/except，这条会抛 RuntimeError。
    """
    import app.prereview.pipeline as pipeline_mod

    def boom(*args, **kwargs):
        raise RuntimeError("向量库连不上")

    monkeypatch.setattr(pipeline_mod, "retrieve_chunks", boom)

    decision, detail = run_pre_review(
        "年假天数", "全员", "年假 10 天",
        kb_id="kb-test", user_input="年假应该是 10 天", question="年假有几天？",
        related_chunks=["c1"], chunks=None, chunk_loader=fake_loader,
    )

    assert decision.status == "failed"
    assert "预审未完成（异常）：RuntimeError" in decision.reason
    assert detail["status"] == "failed"
    assert detail["to_db"]["pre_review_status"] is None
    assert detail["versions"]["evidence"] == EVIDENCE_VERSION


def test_empty_chunks_is_pass_not_block():
    """⑤ 缺口类：检索为空 → pass +「不适用」。设计如此，不是 bug。"""
    detail = review(conflict_result(STATUS_NONE, verdicts=0, reason="无相关文档，冲突检测不适用"))

    assert detail["status"] == "pass"
    assert detail["rule_hits"] == ["N0"]
    assert "不适用" in detail["reason"]
    assert detail["contradicting"] == []


def test_manual_path_without_question_or_chunks():
    """⑥ manual 路径：question="" 且没有 related_chunks。

    断言两件事：
    - 不崩（R3 用 SequenceMatcher，空 origin 得 0.0，不产生 R3 failure）；
    - **不因 R1「没有关联片段」落成 failed** —— 退化为本次对照片段的 id，
      否则所有管理员补充都会被标成「预审未完成」。
    """
    detail = review(
        conflict_result(STATUS_POTENTIAL, reason="说法不够明确"),
        question="",
        user_input="年假 10 天，需部门负责人审批",
        related_chunks=[],
    )

    assert detail["status"] == "flag"
    assert detail["to_db"]["pre_review_status"] != "fail"


# ---------------- 明细结构 ----------------


def test_detail_keeps_only_contradicting_and_clips_text():
    """明细不存全部 verdicts：5 段候选的 evidence 会涨 2–3KB，审核台只看矛盾项。"""
    long_reason = "冲" * 400
    conflict = conflict_result(STATUS_CONFLICT, n_contradicting=1)
    conflict.contradicting[0]["reason"] = long_reason

    detail = review(conflict)

    assert len(detail["contradicting"]) == 1
    assert len(detail["contradicting"][0]["reason"]) == 120
    assert set(detail) >= {
        "status", "rule_hits", "conflict_status", "contradicting",
        "degraded_count", "versions", "scores",
    }
    assert detail["scores"] is None          # RAGAS 未在节点内计算
    assert detail["versions"]["policy"] == policy_version()
    assert detail["policy"]["min_contradictions"] == 1   # 策略全量入档，Day 31 不用翻 git


def test_degraded_chunks_are_counted():
    conflict = conflict_result(STATUS_CONFLICT, n_contradicting=1)
    conflict.degraded = [{"chunk_id": "c1", "why": "模型漏判"}]
    assert review(conflict)["degraded_count"] == 1


def test_build_detail_without_conflict_is_failed():
    """编排阶段就崩了（conflict 为 None）：明细仍要能组装，且标 failed。"""
    from app.prereview.decide import DECISION_FAILED, Decision

    detail = build_detail(Decision(DECISION_FAILED, "预审未完成：未执行冲突检测"))
    assert detail["conflict_status"] == STATUS_FAILED
    assert detail["contradicting"] == []
