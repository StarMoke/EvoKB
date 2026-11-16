"""LangGraph 图 1：缺口流程（设计文档 §4.8）。

qa_answered_poorly → dedup_gaps → save_gap → END

- 触发：一次答不好的问答（is_gap=True，由 ask() 判定后调用，图内**不再重判**）
- 不带 checkpointer、不跨天：生命周期归数据库（§3.2）
- dedup_gaps 本日用「规范化后精确匹配」占位，Day 12 换成向量粗筛 + LLM 判重
- 存法：每次出现记一行，同簇共享 cluster_id；count 恒 1，真值 = GROUP BY cluster_id

节点异常会原样冒泡给调用方（ask() 里 try/except + 记日志），图本身不吞异常。
"""

import uuid
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from app.db.enums import GapStatus
from app.db.models import KnowledgeGap
from app.db.session import SessionLocal as _default_session_factory
from app.gaps.detect import normalize_question, reason_from_answer_status


class GapState(TypedDict, total=False):
    qa_record_id: str
    kb_id: str
    question: str
    answer_status: str
    # qa_answered_poorly 填充
    reason: str
    # dedup_gaps 填充
    cluster_id: str
    existing_gap_id: Optional[str]
    # save_gap 填充
    gap_id: str


def build_gap_graph(session_factory=None):
    """编译图 1。session_factory 不传时用进程默认的 SessionLocal（测试注入临时库）。"""
    factory = session_factory if session_factory is not None else _default_session_factory

    def qa_answered_poorly(state: GapState) -> dict:
        # 只做 reason 映射 + 问法规范化，不判断「是不是缺口」（is_gap 是唯一出口）
        return {
            "reason": reason_from_answer_status(state["answer_status"]),
            "question": normalize_question(state["question"]),
        }

    def dedup_gaps(state: GapState) -> dict:
        """精确匹配占位：同 kb_id + 同规范化问题 + open 的已有缺口，复用其 cluster_id。"""
        db = factory()
        try:
            existing = (
                db.query(KnowledgeGap)
                .filter(
                    KnowledgeGap.kb_id == state["kb_id"],
                    KnowledgeGap.question == state["question"],
                    KnowledgeGap.status == GapStatus.OPEN.value,
                )
                .first()
            )
            if existing is not None:
                return {"cluster_id": existing.cluster_id, "existing_gap_id": existing.id}
            return {"cluster_id": str(uuid.uuid4()), "existing_gap_id": None}
        finally:
            db.close()

    def save_gap(state: GapState) -> dict:
        """每次出现记一行：无条件新建（count 恒 1），cluster_id 由 dedup_gaps 决定。"""
        db = factory()
        try:
            gap = KnowledgeGap(
                id=str(uuid.uuid4()),
                kb_id=state["kb_id"],
                qa_record_id=state["qa_record_id"],
                question=state["question"],
                reason=state["reason"],
                cluster_id=state["cluster_id"],
                count=1,
                status=GapStatus.OPEN.value,
            )
            db.add(gap)
            db.commit()
            return {"gap_id": gap.id}
        finally:
            db.close()

    graph = StateGraph(GapState)
    graph.add_node("qa_answered_poorly", qa_answered_poorly)
    graph.add_node("dedup_gaps", dedup_gaps)
    graph.add_node("save_gap", save_gap)
    graph.add_edge(START, "qa_answered_poorly")
    graph.add_edge("qa_answered_poorly", "dedup_gaps")
    graph.add_edge("dedup_gaps", "save_gap")
    graph.add_edge("save_gap", END)
    return graph.compile()  # 不传 checkpointer：一次事件跑完就结束


def run_gap_graph(
    qa_record_id: str,
    kb_id: str,
    question: str,
    answer_status: str,
    session_factory=None,
) -> dict:
    """触发图 1 的入口：写一条缺口（失败由调用方捕获，不影响问答返回）。"""
    inputs: GapState = {
        "qa_record_id": qa_record_id,
        "kb_id": kb_id,
        "question": question,
        "answer_status": answer_status,
    }
    return build_gap_graph(session_factory).invoke(inputs)
