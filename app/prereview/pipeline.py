"""预审总装（Day 25）：把 ①冲突检测 ②证据核对 ③裁决 串成一次调用。

图 2 的 `auto_pre_review` 节点只调 `run_pre_review()` 一行 —— 编排逻辑集中在这里，
节点保持「一行取值、一行返回」的薄壳，这样单测不必编译整张图。

## 三步与各自的失败语义（不要在这里重写）

| 步 | 模块 | 失败时 |
|---|---|---|
| 冲突检测 | `conflict.detect_conflict` | 内部重试 3 次，失败返回 `status=failed`（不外抛） |
| 证据核对 | `evidence.check_evidence` | 规则失败写进 `failures`，不外抛 |
| 裁决 | `decide.decide` | 纯函数，不会失败 |

所以本模块的 `try/except` 兜的是**它们之外的意外**：向量库连不上、嵌入模型加载不出来、
chunks 结构坏掉、`experience_text` 收到怪类型。这类问题既不能吞成 pass（污染通道），
也不该让用户这条纠正丢掉（预审是辅助环节，不是提交门槛）——
统一转成 `Decision(failed)`，落库时经 `to_db_fields()` 变成 `pre_review_status=NULL`。

## RAGAS 为什么不在这里

`score_candidate_sync` 约 5.4 秒/次 + 一次额外 LLM 调用，而评分只做排序（ADR 0010）。
放进节点 = 每次提交纠正卡 5 秒以上，换来的只是一个不影响 block 判断的分数。
所以这里 `scores=None`、`parts["scoring"]` 留空，RAGAS 留在离线批跑
（`experiments/eval_scoring.py`）。

## 证据核对的 id 用哪一份（manual 路径的坑）

`related_chunks` 来自 `qa_records` 的 top-k，**manual 路径没有**（不来自问答）。
若直接传空列表，`check_evidence` 的 R1「关联片段取不到正文」判失败，
`decide` 第 3 步 `integrity_failure_to="failed"` → 每个管理员补充都成「预审未完成」。
而 R1 真正要问的是「这次预审有没有可核对的正文」，manual 候选的正文来源就是它这次
检索到的片段 —— 所以退化为 `related_chunks or [检索片段的 id]`。

## 缺口类为什么是 pass（真实验收修正了一条想当然）

预期是「缺口类检索为空 → `detect_conflict` 返回 `none` → `decide` 第 2 步 →
`pass` + `rule_hits=["N0"]`」。
Day 25 真实跑下来，缺口类实际走的是**另一条路**：向量库只要非空，`retrieve_chunks` 总能捞出 top-k
高度不相关的片段，于是 `conflict.status = none` 但 `verdicts` 非空 → 第 2 步的条件
（`status == none and not verdicts`）不成立 → 一路落到第 7 步「未发现与文档矛盾」→ `pass`，
`rule_hits = []`。

结论：**两条路都落到 pass，但只有检索真的为空时才出 `N0`**。
所以不要拿 `rule_hits == ["N0"]` 当「缺口类」的标记去统计，用 `conflict_status` +
候选是否来自缺口（`gap_id` / `is_gap`）分。Day 24 报告里「缺口类 22 条全部放行」也是这个机制，
看到「缺口类几乎全 pass」不要去查 bug。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.experiences.compare import experience_text
from app.prereview.conflict import (
    STATUS_FAILED,
    ConflictResult,
    detect_conflict,
    retrieve_chunks,
)
from app.prereview.decide import (
    DECISION_FAILED,
    DEFAULT_POLICY,
    Decision,
    Policy,
    decide,
    to_db_fields,
)
from app.prereview.evidence import MAX_REPEAT_RATIO, SIM_FLOOR, check_evidence

logger = logging.getLogger(__name__)

# 明细里的截断长度：审核台只看得到矛盾那几条，不需要整段原文；
# 不截断时每条候选的 evidence 会涨 2–3KB（5 段 × quote + reason）。
DETAIL_TEXT_MAX = 120

# 证据核对没有 prompt，规则版本只能由阈值指纹决定：
# 改了 SIM_FLOOR / MAX_REPEAT_RATIO，版本自动变（Day 31 排查旧数据时能对上号）。
EVIDENCE_VERSION = "evidence-v1:" + hashlib.sha256(
    f"{SIM_FLOOR}:{MAX_REPEAT_RATIO}".encode()
).hexdigest()[:8]


def policy_version(policy: Policy = DEFAULT_POLICY) -> str:
    """策略指纹：改了阈值/去向，版本自动变，不用手工 bump。"""
    blob = json.dumps(policy.as_dict(), sort_keys=True, ensure_ascii=False)
    return "policy-v1:" + hashlib.sha256(blob.encode()).hexdigest()[:8]


def run_pre_review(
    title: str,
    scope: str,
    content: str,
    *,
    kb_id: str,
    user_input: str = "",
    question: str = "",
    related_chunks: Optional[Sequence[str]] = None,
    policy: Policy = DEFAULT_POLICY,
    llm=None,
    vector_store=None,
    embeddings=None,
    chunk_loader=None,
    conflict: Optional[ConflictResult] = None,
    chunks: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Decision, Dict[str, Any]]:
    """跑一遍预审，返回 `(decision, evidence.pre_review 明细)`。

    `conflict` / `chunks` 只给测试注入（跳过 LLM 与向量库）；生产路径都不传。

    **本函数不会抛异常。** 任何意外 → `Decision(failed)`。
    """
    try:
        text = experience_text(title, scope, content)
        if chunks is None and conflict is None:
            chunks = retrieve_chunks(
                kb_id,
                text,
                related_chunk_ids=list(related_chunks or []) or None,
                vector_store=vector_store,
            )
        if conflict is None:
            conflict = detect_conflict(text, chunks or [], llm=llm)

        # 证据核对的 id：用户纠正用 qa_records 的 top-k；manual 路径退化为本次对照片段
        evidence_ids = [cid for cid in (related_chunks or []) if cid]
        if not evidence_ids:
            evidence_ids = [
                c["chunk_id"] for c in (chunks or []) if c.get("chunk_id")
            ]
        evidence = check_evidence(
            origin=question or "",
            correction=user_input,
            related_chunk_ids=evidence_ids,
            chunk_loader=chunk_loader,
            kb_id=kb_id,
            embeddings=embeddings,
        )

        # scores=None：RAGAS 不进图（见模块 docstring）
        decision = decide(conflict, evidence, policy, scores=None)
    except Exception as exc:  # noqa: BLE001 —— 预审是辅助环节，绝不外抛（见 docstring）
        logger.exception("预审未完成：编排阶段抛出异常")
        decision = Decision(DECISION_FAILED, f"预审未完成（异常）：{type(exc).__name__}")
        return decision, build_detail(decision, conflict, policy)

    return decision, build_detail(decision, conflict, policy)


def _clip(value: Any) -> str:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text[:DETAIL_TEXT_MAX]


def build_detail(
    decision: Decision,
    conflict: Optional[ConflictResult] = None,
    policy: Policy = DEFAULT_POLICY,
) -> Dict[str, Any]:
    """组装 `evidence.pre_review`。只存矛盾项，不存全部 verdicts。"""
    contradicting: List[Dict[str, str]] = []
    degraded_count = 0
    conflict_status = STATUS_FAILED
    conflict_version = ""
    if conflict is not None:
        conflict_status = conflict.status
        conflict_version = conflict.version or ""
        degraded_count = len(conflict.degraded or [])
        for item in conflict.contradicting or []:
            if not isinstance(item, dict):
                continue
            contradicting.append({
                "chunk_id": _clip(item.get("chunk_id")),
                "quote": _clip(item.get("quote")),
                "reason": _clip(item.get("reason")),
            })

    return {
        "status": decision.status,
        "reason": _clip(decision.reason),
        "rule_hits": list(decision.rule_hits or []),
        "conflict_status": conflict_status,
        "conflict_reason": _clip("" if conflict is None else conflict.reason),
        "contradicting": contradicting,
        "degraded_count": degraded_count,
        "versions": {
            "conflict": conflict_version,
            "evidence": EVIDENCE_VERSION,
            "policy": policy_version(policy),
        },
        # 策略全量也存一份：Day 31 对比不同参数下的历史结果时不用去翻 git
        "policy": policy.as_dict(),
        # RAGAS 不在本节点计算（离线批跑），显式写 null 而不是漏字段 —— 免得以后
        # 有人以为「没分数」是 bug
        "scores": None,
        # 落库映射的唯一实现来自 decide.to_db_fields()，这里只做留档，节点不直接用
        "to_db": to_db_fields(decision),
    }
