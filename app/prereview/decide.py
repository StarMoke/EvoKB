"""自动预审裁决（Day 24）：把三步结果合成 `pass / flag / block / failed`。

## 为什么是纯函数

`decide()` 只吃三个结果对象 + `Policy`，**不调 LLM、不连库、不读环境**。
这样同一批 raw 结果可以离线扫任意策略（`experiments/eval_prereview.py --stage sweep`），
扫 20 种组合也是 0 次模型调用 —— 阈值调优的钱只花一次。

## 优先级（写死，顺序错了指标就废）

| 顺序 | 条件 | 结果 |
|---|---|---|
| 1 | 冲突检测没跑或 `failed` | `failed`（基础设施问题，不是判断） |
| 2 | 无相关文档（冲突检测 `none` 且没有段落） | `pass`（设计 §4.4：缺口类天然不适用） |
| 3 | 证据核对 R1 完整性失败（片段取不到正文） | `policy.integrity_failure_to`（默认 `failed`） |
| 4 | 明确矛盾数 ≥ `min_contradictions` | `block` |
| 5 | 证据核对 R3（与原问题重复度 ≥0.85） | `block` |
| 6 | 冲突检测 `potential`，或矛盾数没到门槛 | `policy.potential_to`（默认 `flag`） |
| 7 | 其余 | `pass` |

**failed 绝不能退化成 pass / flag**：预审静默放行等于污染知识库，
与 Day 15「失败不猜 new」、Day 22「失败不猜 none」是同一条原则。

## failed 怎么落库（Day 25 会踩的坑，这里提前定）

`app/db/enums.py` 的 `PreReviewStatus` **只有 `pass / flag / block`，没有 `failed`**。三种做法：

| 做法 | 评价 |
|---|---|
| 加枚举值 `failed` | 要写迁移，且 Day 25 的筛选/排序逻辑全要过一遍 |
| 落成 `flag` + reason 前缀 | 「没做完」混进「重点提示」，Day 24 的 flag 率会虚高 —— **否** |
| **`pre_review_status = NULL` + `pre_review_reason = "预审未完成：…"`** | **采纳** |

采纳理由：不动表结构（该列本来就 nullable），且 Day 25 审核台能把 NULL 归入「待处理」而不是 flag。

`to_db_fields()` 就是这条映射的唯一实现，Day 25 直接调用它，不要再手写一遍。

## rule_hits

记录命中的规则代号，Day 24 的报告要按规则拆开统计：
`C1` 明确矛盾 / `C2` 潜在矛盾 / `R1` 证据完整性 / `R3` 无效纠正 / `N0` 无相关文档。
这是「三步各自贡献了多少拦截」的唯一证据 —— 不要写成「三步联合拦截」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

from app.prereview.conflict import (
    STATUS_CONFLICT,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_POTENTIAL,
    ConflictResult,
)
from app.prereview.evidence import EvidenceResult

STATUS_PASS = "pass"
STATUS_FLAG = "flag"
STATUS_BLOCK = "block"
DECISION_FAILED = "failed"

RULE_CONFLICT = "C1"
RULE_POTENTIAL = "C2"
RULE_EVIDENCE_INTEGRITY = "R1"
RULE_EVIDENCE_REPEAT = "R3"
RULE_NO_DOCS = "N0"


@dataclass(frozen=True)
class Policy:
    """裁决策略。全部可离线扫描，改一项不用重跑模型。"""

    block_on_conflict: bool = True
    potential_to: Literal["flag", "block", "pass"] = "flag"
    min_contradictions: int = 1
    integrity_failure_to: Literal["failed", "block"] = "failed"
    repeat_to_block: bool = True

    def as_dict(self) -> Dict[str, Any]:
        return {
            "block_on_conflict": self.block_on_conflict,
            "potential_to": self.potential_to,
            "min_contradictions": self.min_contradictions,
            "integrity_failure_to": self.integrity_failure_to,
            "repeat_to_block": self.repeat_to_block,
        }


DEFAULT_POLICY = Policy()


@dataclass
class Decision:
    status: Literal["pass", "flag", "block", "failed"]
    reason: str
    rule_hits: List[str] = field(default_factory=list)
    parts: Dict[str, Any] = field(default_factory=dict)


def _relation(failures: List[Dict[str, Any]], rule: str) -> Optional[Dict[str, Any]]:
    return next((f for f in failures if f.get("rule") == rule), None)


def decide(
    conflict: Optional[ConflictResult],
    evidence: Optional[EvidenceResult],
    policy: Policy = DEFAULT_POLICY,
    scores: Optional[Dict[str, Any]] = None,
) -> Decision:
    """把三步结果合成一个裁决。纯函数，可对同一份输入反复求值不同 policy。"""
    parts: Dict[str, Any] = {
        "conflict": None if conflict is None else {
            "status": conflict.status,
            "reason": conflict.reason,
            "n_contradicting": len(conflict.contradicting),
            "version": conflict.version,
        },
        "evidence": None if evidence is None else {
            "passed": evidence.passed,
            "failures": evidence.failures,
            "detail": evidence.detail,
        },
        "scoring": scores,
    }

    # 1) 基础设施问题：没跑 / 失败
    if conflict is None:
        return Decision(DECISION_FAILED, "预审未完成：未执行冲突检测", [STATUS_FAILED], parts)
    if conflict.status == STATUS_FAILED:
        return Decision(DECISION_FAILED, f"预审未完成：{conflict.reason}", [STATUS_FAILED], parts)

    # 2) 无相关文档：缺口类天然不适用，不能因为「没得比」就拦
    if conflict.status == STATUS_NONE and not conflict.verdicts:
        return Decision(STATUS_PASS, "无相关文档，冲突检测不适用", [RULE_NO_DOCS], parts)

    # 3) 证据完整性失败（片段取不到正文）
    integrity = None if evidence is None else _relation(evidence.failures, RULE_EVIDENCE_INTEGRITY)
    if integrity is not None:
        target = policy.integrity_failure_to
        why = f"证据核对失败：{integrity.get('why', '')}"
        return Decision(target, why, [RULE_EVIDENCE_INTEGRITY], parts)

    # 4) 明确矛盾（可要求多处）
    n_conflict = len(conflict.contradicting)
    if conflict.status == STATUS_CONFLICT and policy.block_on_conflict:
        if n_conflict >= policy.min_contradictions:
            return Decision(
                STATUS_BLOCK,
                f"{n_conflict} 处与文档明确矛盾（{conflict.version}）",
                [RULE_CONFLICT],
                parts,
            )

    # 5) 与原问题重复 → 无效纠正
    repeat = None if evidence is None else _relation(evidence.failures, RULE_EVIDENCE_REPEAT)
    if repeat is not None and policy.repeat_to_block:
        return Decision(STATUS_BLOCK, f"证据核对失败：{repeat.get('why', '')}",
                        [RULE_EVIDENCE_REPEAT], parts)

    # 6) 潜在矛盾（或矛盾数未达门槛）
    if conflict.status == STATUS_CONFLICT:
        return Decision(
            policy.potential_to,
            f"矛盾数 {n_conflict} 未达门槛 {policy.min_contradictions}",
            [RULE_POTENTIAL],
            parts,
        )
    if conflict.status == STATUS_POTENTIAL:
        return Decision(policy.potential_to, f"潜在矛盾：{conflict.reason}",
                        [RULE_POTENTIAL], parts)

    # 7) 其余
    return Decision(STATUS_PASS, "未发现与文档矛盾，证据核对通过", [], parts)


def to_db_fields(decision: Decision) -> Dict[str, Optional[str]]:
    """映射到 `experiences.pre_review_status / pre_review_reason`。

    `failed` 落成 **NULL + 前缀**（见模块 docstring）：不动表结构，
    且审核台能把 NULL 当成「待处理」而不是「flag 重点提示」。
    """
    if decision.status == DECISION_FAILED:
        return {"pre_review_status": None, "pre_review_reason": decision.reason}
    return {"pre_review_status": decision.status, "pre_review_reason": decision.reason}
