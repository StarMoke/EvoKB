"""LangGraph 图 1：缺口流程（设计文档 §4.8）。

qa_answered_poorly → dedup_gaps → save_gap → END

- 触发：一次答不好的问答（is_gap=True，由 ask() 判定后调用，图内**不再重判**）
- 不带 checkpointer、不跨天：生命周期归数据库（§3.2）
- dedup_gaps（Day 12）：精确匹配(第0阶段) → 向量粗筛 → LLM 判重，见 app/gaps/cluster.py
- 存法：每次出现记一行，同簇共享 cluster_id；count 恒 1，真值 = GROUP BY cluster_id
- 整条图共用同一个 db session（Day 12 修 Day 11 遗留：dedup 与 save 各开一个 session，
  并发同问时会各自新建簇）

节点异常会原样冒泡给调用方（ask() 里 try/except + 记日志），图本身不吞异常。
"""

import json
import uuid
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from app.config import settings
from app.db.enums import GapStatus
from app.db.models import KnowledgeGap
from app.db.session import SessionLocal as _default_session_factory
from app.gaps.cluster import dedup_decision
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
    dedup_evidence: dict
    # save_gap 填充
    gap_id: str


def build_gap_graph(db, embeddings=None, llm=None, tau_low=None, k=None):
    """编译图 1。db 是整条图共用的 session（由 run_gap_graph 开好传入）。

    embeddings / llm 允许为 None：dedup_decision 会在真正需要时惰性解析
    （精确匹配命中 / 空库时不加载嵌入模型，见 app/gaps/cluster.py）。
    """
    tau = settings.dedup_tau_low if tau_low is None else tau_low
    cand_k = settings.dedup_candidate_k if k is None else k

    def qa_answered_poorly(state: GapState) -> dict:
        # 只做 reason 映射 + 问法规范化，不判断「是不是缺口」（is_gap 是唯一出口）
        return {
            "reason": reason_from_answer_status(state["answer_status"]),
            "question": normalize_question(state["question"]),
        }

    def dedup_gaps(state: GapState) -> dict:
        decision = dedup_decision(
            db, state["kb_id"], state["question"], embeddings, llm, tau, cand_k
        )
        return {
            "cluster_id": decision["cluster_id"],
            "existing_gap_id": decision["existing_gap_id"],
            "dedup_evidence": decision["evidence"],
        }

    def save_gap(state: GapState) -> dict:
        """每次出现记一行：无条件新建（count 恒 1），cluster_id 由 dedup_gaps 决定。"""
        gap = KnowledgeGap(
            id=str(uuid.uuid4()),
            kb_id=state["kb_id"],
            qa_record_id=state["qa_record_id"],
            question=state["question"],
            reason=state["reason"],
            cluster_id=state["cluster_id"],
            count=1,
            status=GapStatus.OPEN.value,
            dedup_evidence=json.dumps(state.get("dedup_evidence"), ensure_ascii=False),
        )
        db.add(gap)
        db.commit()
        return {"gap_id": gap.id}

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
    embeddings=None,
    llm=None,
    tau_low=None,
    k=None,
) -> dict:
    """触发图 1 的入口：写一条缺口（失败由调用方捕获，不影响问答返回）。

    整条图共用一个 db session，避免 dedup 查询与 save 写入之间出现并发建簇窗口。
    """
    factory = session_factory if session_factory is not None else _default_session_factory
    db = factory()
    try:
        graph = build_gap_graph(db, embeddings=embeddings, llm=llm, tau_low=tau_low, k=k)
        return graph.invoke({
            "qa_record_id": qa_record_id,
            "kb_id": kb_id,
            "question": question,
            "answer_status": answer_status,
        })
    finally:
        db.close()
