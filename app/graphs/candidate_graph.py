"""LangGraph 图 2：候选流程（设计文档 §4.8 / Day 17）。

new_source → extract_candidate → compare_existing → auto_pre_review → save_candidate → END

两个入口走同一张图：
- 用户纠正（source=correction）：LLM 从自由文本提取
- 管理员补充（source=manual）：**直接透传，不调 LLM**
  管理员给的是结构化字段，再让模型「提取」一遍既没必要，又平白多一个编造面；
  §4.3 要求 evidence 存「补充原文」，透传正好原样保留。

失败语义（图本身不吞异常，由 API 层映射成 HTTP —— 沿用 Day 11 的约定）：
| 节点失败              | 结果                                                          |
|-----------------------|---------------------------------------------------------------|
| extract 抛异常        | 向上抛 → 500，不写库                                           |
| extract 判不可提取    | NothingExtractable 向上抛 → 422，不写库                        |
| compare 失败          | 候选照常保存，relation=None，compare_failed=True 写进 evidence  |
| pre_review（本日占位） | 直接 pass，pre_review_reason 写「占位:Day 25 替换」            |
| save 撞唯一索引        | 回滚 → 返回已有那条，created=False                             |

幂等（同一条问答已有进行中的纠正候选）**在接口层判断**，命中就不进图——省一次 LLM 调用；
save 里仍捕获 IntegrityError 作并发兜底（Day 14 的双保险）。

本图**不调用 transition()**：创建候选不是状态迁移，也不写 status_changes（Day 16 约定）。
"""

import json
import operator
import uuid
from typing import Annotated, Any, Dict, List, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.exc import IntegrityError

from app.db.enums import ExperienceSource, ExperienceStatus, PreReviewStatus
from app.db.models import Experience
from app.db.session import SessionLocal
from app.experiences.compare import compare_against, verified_experiences
from app.experiences.extract import (
    EXTRACT_VERSION,
    ensure_extractable,
)
from app.experiences.extract import (
    extract_candidate as extract_with_llm,
)

# 与 experiences.title 列宽一致（Day 14 的 correct.py 也有一份，第 3 步统一到本模块）
TITLE_MAX = 500

# 占位值：Day 25 用真实的预审结果替换，别留空，否则到时分不清哪些是占位写的
PRE_REVIEW_PLACEHOLDER = "占位:Day 25 替换"


def find_active_correction(db, qa_record_id: Optional[str]):
    """这条问答当前进行中的纠正候选（rejected/deprecated 不算）。

    幂等查询：接口层在**调 LLM 之前**先用它，命中就不进图；
    save_candidate 撞唯一索引时也用它回查（并发兜底）。
    """
    if not qa_record_id:
        return None
    return (
        db.query(Experience)
        .filter(
            Experience.qa_record_id == qa_record_id,
            Experience.source == ExperienceSource.CORRECTION.value,
            Experience.status.in_(
                (ExperienceStatus.CANDIDATE.value, ExperienceStatus.VERIFIED.value)
            ),
        )
        .first()
    )

class CandidateState(TypedDict, total=False):
    # ---------- 输入（两个入口填）----------
    source: str                   # correction / manual
    kb_id: str
    qa_record_id: Optional[str]   # manual 路径为 None
    gap_id: Optional[str]         # manual 路径为 None
    related_chunks: List[str]     # correction 取 qa_records 的全部 top-k
    question: str                 # manual 路径可为空
    answer: str                   # manual 路径可为空
    user_input: str               # 用户纠正原文 / 管理员补充原文（evidence 用）
    manual_title: str             # 仅 manual
    manual_content: str           # 仅 manual
    manual_scope: str             # 仅 manual，默认「全员」
    submitted_by: str             # 提交人（暂无用户体系，代填）

    # ---------- extract_candidate 写 ----------
    title: str
    content: str
    scope: str
    extract_version: Optional[str]   # manual 路径为 None
    quotes: List[str]                # manual 路径为 []

    # ---------- compare_existing 写 ----------
    relation: Optional[str]              # new / update / conflict / None（比对失败）
    target_experience_id: Optional[str]
    compare: Dict[str, Any]              # compare_version / similarity / reason / matches

    # ---------- auto_pre_review 写 ----------
    pre_review_status: str               # 本日恒 pass
    pre_review_reason: str

    # ---------- save_candidate 写 ----------
    experience_id: str
    created: bool

    # 节点轨迹（reducer 累加，排查时能看到跑到哪一步）
    trace: Annotated[list, operator.add]

def build_candidate_graph(db, llm=None, embeddings=None, tau_low=None, k=None):
    """编译图 2。db 由 run_candidate_graph 开好传入，整条图共用一个 session。

    llm / embeddings 允许传 None：真正需要时才解析（manual 路径永远不碰 LLM）。
    """

    def _llm():
        if llm is not None:
            return llm
        from app.llm.client import get_llm

        return get_llm()

    def new_source(state: CandidateState) -> dict:
        """入口校验：来源合法、原文非空。

        两个入口共用：correction 的原文是用户纠正，manual 的原文是管理员补充的内容。
        """
        source = (state.get("source") or "").strip()
        if source not in (
            ExperienceSource.CORRECTION.value,
            ExperienceSource.MANUAL.value,
        ):
            raise ValueError(f"未知的候选来源：{source!r}")

        user_input = (state.get("user_input") or "").strip()
        if not user_input and source == ExperienceSource.MANUAL.value:
            # 管理员的「补充原文」就是它填的内容；不让调用方传两遍同一个串
            user_input = (state.get("manual_content") or "").strip()
        if not user_input:
            raise ValueError("候选内容不能为空")

        return {
            "source": source,
            "user_input": user_input,
            "trace": ["new_source"],
        }

    def extract_candidate(state: CandidateState) -> dict:
        """取得 title / content / scope / quotes。

        correction：调 LLM 提取，并过 ensure_extractable（不可提取抛异常给 API 层）。
        manual    ：直接透传结构化字段，**不调 LLM**——管理员给的就是结构化内容，
                    再让模型「提取」一遍既没必要，又多一个编造面。
        """
        if state["source"] == ExperienceSource.MANUAL.value:
            title = (state.get("manual_title") or "").strip()
            content = (state.get("manual_content") or "").strip()
            scope = (state.get("manual_scope") or "").strip() or "全员"
            if not title:
                raise ValueError("管理员补充必须填写标题")
            if not content:
                raise ValueError("管理员补充必须填写内容")
            return {
                "title": title[:TITLE_MAX],
                "content": content,
                "scope": scope,
                "extract_version": None,   # 没过 LLM，不编造版本号
                "quotes": [],
                "trace": ["extract_candidate:manual"],
            }

        candidate = extract_with_llm(
            state.get("question", ""),
            state.get("answer", ""),
            state["user_input"],
            _llm(),
        )
        # 第二道闸门：不可提取时抛 NothingExtractable，由图外映射成 422
        ensure_extractable(candidate)
        return {
            "title": (candidate.title or "")[:TITLE_MAX],
            "content": candidate.content,
            "scope": (candidate.scope or "").strip() or "全员",
            "extract_version": EXTRACT_VERSION,
            "quotes": list(candidate.evidence or []),
            "trace": ["extract_candidate:llm"],
        }

    def compare_existing(state: CandidateState) -> dict:
        """与已验证经验比对。

        失败不抛出：Day 15 的 compare_against 内部已转成 relation=None +
        compare_failed=True，图不需要为它加条件边。
        """
        existing = verified_experiences(db, state["kb_id"])
        result = compare_against(
            {
                "title": state["title"],
                "scope": state["scope"],
                "content": state["content"],
            },
            existing,
            embeddings=embeddings,
            # 传原值（可能是 None）：compare_against 自己惰性解析，
            # 库\u91cc没有已验证经验时连 LLM 都不构造
            llm=llm,
            tau_low=tau_low,
            k=k,
        )
        return {
            "relation": result["relation"],
            "target_experience_id": result["target_experience_id"],
            "compare": {
                "compare_version": result["compare_version"],
                "similarity": result["similarity"],
                "reason": result["reason"],
                "compare_failed": result["compare_failed"],
                "matches": result["matches"],
            },
            "trace": ["compare_existing"],
        }

    def auto_pre_review(state: CandidateState) -> dict:
        """占位节点：Day 25 换成真实的冲突检测 + 证据核对 + RAGAS。"""
        return {
            "pre_review_status": PreReviewStatus.PASS.value,
            "pre_review_reason": PRE_REVIEW_PLACEHOLDER,
            "trace": ["auto_pre_review"],
        }

    def save_candidate(state: CandidateState) -> dict:
        """落库。不调 transition、不写 status_changes（创建不是迁移）。

        撞部分唯一索引说明并发下已有另一条进行中的纠正候选 → 回滚并返回那条。
        """
        evidence = json.dumps(
            {
                "extract_version": state.get("extract_version"),
                "user_input": state["user_input"],
                "quotes": state.get("quotes") or [],
                "submitted_by": state.get("submitted_by") or "system",
                "compare": state.get("compare") or {},
            },
            ensure_ascii=False,
        )

        exp = Experience(
            id=str(uuid.uuid4()),
            kb_id=state["kb_id"],
            gap_id=state.get("gap_id"),
            qa_record_id=state.get("qa_record_id"),
            title=state["title"],
            content=state["content"],
            source=state["source"],
            relation=state.get("relation"),           # Day 15 的结果，可能为 None
            target_experience_id=state.get("target_experience_id"),
            status=ExperienceStatus.CANDIDATE.value,
            scope=state["scope"],
            evidence=evidence,
            related_chunks=json.dumps(state.get("related_chunks") or []),
            pre_review_status=state.get(
                "pre_review_status", PreReviewStatus.PASS.value
            ),
            pre_review_reason=state.get("pre_review_reason", PRE_REVIEW_PLACEHOLDER),
        )
        db.add(exp)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = find_active_correction(db, state.get("qa_record_id"))
            if existing is None:
                raise
            return {
                "experience_id": existing.id,
                "created": False,
                "trace": ["save_candidate:duplicate"],
            }

        return {
            "experience_id": exp.id,
            "created": True,
            "trace": ["save_candidate"],
        }

    graph = StateGraph(CandidateState)
    graph.add_node("new_source", new_source)
    graph.add_node("extract_candidate", extract_candidate)
    graph.add_node("compare_existing", compare_existing)
    graph.add_node("auto_pre_review", auto_pre_review)
    graph.add_node("save_candidate", save_candidate)

    graph.add_edge(START, "new_source")
    graph.add_edge("new_source", "extract_candidate")
    graph.add_edge("extract_candidate", "compare_existing")
    graph.add_edge("compare_existing", "auto_pre_review")
    graph.add_edge("auto_pre_review", "save_candidate")
    graph.add_edge("save_candidate", END)
    return graph.compile()   # 不传 checkpointer：一次事件跑完就结束（§3.2）

def run_candidate_graph(
    payload: Dict[str, Any],
    session_factory=None,
    llm=None,
    embeddings=None,
    tau_low=None,
    k=None,
) -> Dict[str, Any]:
    """图 2 的入口：开 session → 跑图 → 关 session。失败原样冒泡给 API 层。

    注意：这个 session 在 LLM 调用期间是被持有的（Day 14 的 D-1），Day 17 接受；
    改成异步是 Day 28 的事。
    """
    factory = session_factory if session_factory is not None else SessionLocal
    db = factory()
    try:
        graph = build_candidate_graph(
            db, llm=llm, embeddings=embeddings, tau_low=tau_low, k=k
        )
        return graph.invoke(payload)
    finally:
        db.close()
