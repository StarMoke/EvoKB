"""缺口聚类去重：向量粗筛 + LLM 结构化判重（两阶段，设计文档 §4.2 / Day 12）。

为什么两阶段（ADR 0001 实测）：
- 同义问法相似度 0.570–0.888，相近但不同 0.723–0.892，范围重叠
- 单一向量阈值切不开，必须「向量粗筛 + LLM 判重」

阶段（Day 12 最终口径）：
0. 精确匹配：规范化文本完全相同 → 直接合并（Day 11 逻辑保留，最省成本）
1. 向量粗筛：与每个已有簇内**所有**问题取最大余弦相似度，< tau_low 的簇排除
2. LLM 判重：对 top-k 候选（相似度最高者）逐条问「正确答案是否必然相同」，命中即停

失败降级（Claude Day 12 意见 8）：LLM 判重抛异常 → 当新簇 + 标 dedup_failed，绝不丢缺口。
"""

import math
import uuid
from typing import Any, Dict, List

from pydantic import BaseModel, Field

from app.db.enums import GapStatus
from app.db.models import KnowledgeGap
from app.gaps.detect import normalize_question


class SameQuestion(BaseModel):
    """LLM 判重结果：两个问题是否同一缺口（主体 / 属性 / 适用条件完全一致）"""

    same: bool = Field(description="两个问题询问的主体、属性、适用条件是否完全一致")
    reason: str = Field(description="一句话理由")


# 判据是「主体 / 属性 / 适用条件」三要素是否完全一致，不是「答案是否相同」——
# 缺口本身就是「答不上来的问题」，线上判重拿不到标准答案，只能看问题本身问的是什么。
_SYSTEM_PROMPT = """你要判断两个问题是否指向同一个「知识缺口」。

判据：两个问题询问的**主体、属性、适用条件**是否完全一致。
- 三者都相同 → same=true（只是换说法 / 口语化 / 错别字）
- 任一不同 → same=false
- 如果一个问题问的范围比另一个更大（包含关系，如「年假有几天」vs「工龄 3 年年假几天」），判 false

注意：不要比较答案内容——缺口本身就是「知识库答不上来的问题」，判重时拿不到标准答案，只能看问题本身问的是什么。

示例：
1. 「一线城市员工住宿标准是多少？」 vs 「北上广深员工住一晚报多少钱？」
   → 主体=员工、属性=住宿标准、条件=一线城市，三者一致 → same=true
2. 「员工级住宿标准是多少？」 vs 「总监级住宿标准是多少？」
   → 主体不同（员工级 vs 总监级）→ same=false
3. 「员工出差住宿标准是多少？」 vs 「一线城市员工出差住宿标准是多少？」
   → 前者问所有城市、后者只问一线城市（包含关系）→ same=false
"""


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """余弦相似度（纯 Python，避免额外依赖；bge 向量已归一化，等价于点积）"""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def judge_same_question(question_a: str, question_b: str, llm) -> SameQuestion:
    """LLM 判两个问题是否同一缺口（结构化输出，DeepSeek 必须 function_calling）。"""
    from langchain_core.prompts import ChatPromptTemplate

    prompt = ChatPromptTemplate.from_messages([
        ("system", _SYSTEM_PROMPT),
        ("human", "问题 A：{question_a}\n问题 B：{question_b}"),
    ])
    chain = prompt | llm.with_structured_output(SameQuestion, method="function_calling")
    return chain.invoke({"question_a": question_a, "question_b": question_b})


def _new_cluster(evidence: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "cluster_id": str(uuid.uuid4()),
        "existing_gap_id": None,
        "matched": False,
        "evidence": evidence,
    }


def _resolve_embeddings(embeddings):
    """惰性解析嵌入模型：精确匹配命中 / 空库时不加载（否则每次问缺口都冷加载 40 秒）。"""
    if embeddings is None:
        from app.index.vector_store import get_vector_store

        return get_vector_store().embeddings
    return embeddings


def _resolve_llm(llm):
    if llm is None:
        from app.llm.client import get_llm

        return get_llm()
    return llm


def dedup_decision(
    db,
    kb_id: str,
    question: str,
    embeddings,
    llm,
    tau_low: float = 0.5,
    k: int = 3,
) -> Dict[str, Any]:
    """判断新缺口该并入哪个簇，返回决策（含留痕 evidence）。

    返回：
      cluster_id      —— 最终归属的簇 id（合并 = 已有簇；新建 = 新 UUID）
      matched         —— 是否并入了已有簇
      evidence        —— 留痕：stage / similarity / against / reason / dedup_failed
    """
    norm = normalize_question(question)

    # 第 0 阶段：精确匹配（最省，重复提问最常见）
    exact = (
        db.query(KnowledgeGap)
        .filter(
            KnowledgeGap.kb_id == kb_id,
            KnowledgeGap.question == norm,
            KnowledgeGap.status == GapStatus.OPEN.value,
        )
        .first()
    )
    if exact is not None:
        return {
            "cluster_id": exact.cluster_id,
            "existing_gap_id": exact.id,
            "matched": True,
            "evidence": {"stage": "exact"},
        }

    open_gaps = (
        db.query(KnowledgeGap)
        .filter(
            KnowledgeGap.kb_id == kb_id,
            KnowledgeGap.status == GapStatus.OPEN.value,
        )
        .all()
    )
    if not open_gaps:
        return _new_cluster({"stage": "empty"})

    # 按簇分组：每簇取所有问题（Claude 意见 3：粗筛对簇内全部取最大相似度）
    clusters: Dict[str, List[str]] = {}
    for g in open_gaps:
        clusters.setdefault(g.cluster_id, []).append(g.question)

    embeddings = _resolve_embeddings(embeddings)
    new_vec = embeddings.embed_query(norm)
    all_questions = [q for qs in clusters.values() for q in qs]
    all_vecs = embeddings.embed_documents(all_questions)
    vec_by_q = dict(zip(all_questions, all_vecs))

    scored: List[tuple] = []  # (sim, cluster_id, best_q)
    global_max_sim, global_max_q = -1.0, None
    for cluster_id, qs in clusters.items():
        best_sim, best_q = -1.0, None
        for q in qs:
            sim = cosine_similarity(new_vec, vec_by_q[q])
            if sim > best_sim:
                best_sim, best_q = sim, q
        if best_sim > global_max_sim:
            global_max_sim, global_max_q = best_sim, best_q
        if best_sim >= tau_low:
            scored.append((best_sim, cluster_id, best_q))

    if not scored:
        return _new_cluster({
            "stage": "vector",
            "matched": False,
            "max_similarity": round(global_max_sim, 4),
            "against": global_max_q,
        })

    scored.sort(key=lambda x: x[0], reverse=True)
    candidates = scored[:k]

    llm = _resolve_llm(llm)
    for sim, cluster_id, best_q in candidates:
        try:
            verdict = judge_same_question(question, best_q, llm)
        except Exception:
            # 失败降级：当新簇 + 标 dedup_failed（不丢缺口）
            return _new_cluster({
                "stage": "failed",
                "matched": False,
                "dedup_failed": True,
                "similarity": round(sim, 4),
                "against": best_q,
            })
        if verdict.same:
            return {
                "cluster_id": cluster_id,
                "existing_gap_id": None,
                "matched": True,
                "evidence": {
                    "stage": "llm",
                    "matched": True,
                    "similarity": round(sim, 4),
                    "against": best_q,
                    "reason": verdict.reason,
                },
            }

    return _new_cluster({
        "stage": "llm",
        "matched": False,
        "candidates": [
            {"similarity": round(s, 4), "cluster_id": c} for s, c, _ in candidates
        ],
    })
