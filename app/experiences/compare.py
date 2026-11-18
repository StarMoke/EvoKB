"""候选与已有知识的比对（Day 15）：判断 new / update / conflict。

设计要点（评审后定，见 docs/devlog/day15.md）：

1. **LLM 只回答事实问题，relation 由代码推导**
   模型输出 `same_item`（三要素是否一致）和 `content_relation`（矛盾 / 一致或补充），
   代码映射成 new / update / conflict。映射可测、可复现；直接让模型输出业务标签不稳。

2. **三种关系的定义（写死）**
   - `new`      ：主体、属性、适用条件任一不同，或根本不相关
   - `update`   ：同一事项，新候选与旧经验不矛盾（完全重复，或补充、细化）
   - `conflict` ：同一事项，事实互相矛盾（数值、期限、审批层级、条件不同）
   文本上分不清「政策改了」和「有人说错了」，所以数值不同一律 conflict，交给人工。

3. **scope 必须参与判断**：候选与旧经验的文本都用 title + scope + content
   （`experience_text()`），否则「本科实习 150」与「硕士实习 200」会被当成矛盾，
   实际是不同适用对象 → 应为 new。

4. **比对对象只取同一 kb 下 status=verified 的经验**，内存版从 SQLite 现算相似度
   （SQLite 是唯一事实源；Day 26 回灌后再换成查经验集合）。

5. **失败不猜 new**：嵌入或 LLM 抛异常时返回 `relation=None` + `compare_failed=True`，
   由 Day 17/25 当作「待人工判断」。绝不默认 new——那会让 conflict 判断退化成「总是 new」。

6. **本模块不写库**（纯函数 + 一个取数包装），接线是 Day 17 图 2 的工作。
"""

import hashlib
from typing import Any, Dict, List, Literal, Optional

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field

from app.config import settings
from app.db.enums import ExperienceRelation, ExperienceStatus
from app.db.models import Experience
from app.gaps.cluster import cosine_similarity

# 关系优先级：冲突优先暴露给人工（评审第 4 条）
_PRIORITY = {
    ExperienceRelation.NEW.value: 0,
    ExperienceRelation.UPDATE.value: 1,
    ExperienceRelation.CONFLICT.value: 2,
}


class ContentVerdict(BaseModel):
    """LLM 对「候选 vs 某条已验证经验」的判断结果（只含事实，不含业务标签）。"""

    same_item: bool = Field(
        description="两者询问的主体、属性、适用条件是否完全一致"
    )
    content_relation: Literal["一致或补充", "矛盾"] = Field(
        description="仅 same_item=true 时有意义：两者的事实是否互相矛盾"
    )
    reason: str = Field(description="一句话理由")


SYSTEM_PROMPT = """你要比较「候选知识」与「已有经验」的关系，只回答两个事实问题。

第一步：same_item —— 两者的**主体、属性、适用条件**是否完全一致？
- 三者都一致 → true
- 任一不同 → false。注意：
  - 适用对象不同（本科 vs 硕士、员工级 vs 总监级、普通员工 vs 团队负责人）→ false
  - 问的东西不同（住宿标准 vs 餐饮补贴、期限 vs 金额）→ false
  - 一个是总表、一个只问其中一档（年假全档 vs 工龄 5 年）→ false
  - 两个是不同的条款（周末加班 vs 法定假日加班）→ false

第二步：content_relation —— 在 same_item=true 的前提下，两者的事实是否矛盾？
- 数值、天数、比例、期限、审批层级、适用条件冲突 → "矛盾"
- 完全重复、或只是补充/细化（旧经验说了金额，候选补了适用范围或附加条件）→ "一致或补充"

重要：不要判断「哪个是对的」。文本上分不清「制度改了」和「有人说错了」，
所以只要事实冲突就填"矛盾"，由人工裁决。

示例：
1. 已有「一线城市员工级住宿 500 元/晚（适用范围：一线城市员工级）」
   候选「一线城市员工级住宿 600 元（适用范围：一线城市员工级）」
   → same_item=true，content_relation=矛盾（数值冲突）
2. 已有「远程办公每天补贴 30 元（适用范围：全员）」
   候选「远程办公每天补贴 30 元，每月上限 240 元（适用范围：全员）」
   → same_item=true，content_relation=一致或补充（只是补了上限）
3. 已有「日常实习本科补贴 150 元/天（适用范围：本科实习生）」
   候选「日常实习硕士补贴 200 元/天（适用范围：硕士实习生）」
   → same_item=false（适用对象不同），content_relation 填"一致或补充"即可"""


def compute_compare_version(prompt: str) -> str:
    """比对规则版本：改了 prompt 自动变（Day 17 写进 evidence，Day 19 trace 用）。"""
    digest = hashlib.sha256(prompt.encode("utf-8"))
    return f"compare-v1:{digest.hexdigest()[:8]}"


COMPARE_VERSION = compute_compare_version(SYSTEM_PROMPT)


def experience_text(title: Optional[str], scope: Optional[str], content: Optional[str]) -> str:
    """统一的「经验文本」格式：比对算向量和 Day 26 回灌存向量必须用同一份文本。

    只取 content 会让「本科 150」与「硕士 200」被判成矛盾；带上 scope 才能区分适用对象。
    """
    return (
        f"标题：{(title or '').strip()}\n"
        f"适用范围：{(scope or '').strip()}\n"
        f"内容：{(content or '').strip()}"
    )


def derive_relation(verdict: ContentVerdict) -> str:
    """把 LLM 的事实判断映射成业务关系（纯函数，可单测）。"""
    if not verdict.same_item:
        return ExperienceRelation.NEW.value
    if verdict.content_relation == "矛盾":
        return ExperienceRelation.CONFLICT.value
    return ExperienceRelation.UPDATE.value


def judge_content(candidate_text: str, existing_text: str, llm) -> ContentVerdict:
    """调 LLM 判断两条经验的关系。DeepSeek 必须 function_calling（默认 json_schema 会 400）。"""
    prompt = ChatPromptTemplate.from_messages([
        ("system", SYSTEM_PROMPT),
        ("human", "【候选知识】\n{candidate}\n\n【已有经验】\n{existing}"),
    ])
    chain = prompt | llm.with_structured_output(
        ContentVerdict, method="function_calling"
    )
    return chain.invoke({"candidate": candidate_text, "existing": existing_text})


def _resolve_embeddings(embeddings):
    """惰性解析嵌入模型：容器为空 / 低于阈值时不加载（冷加载 40–50 秒）。

    用共享 VectorStore 里的那一个，不要调 get_embeddings()（每次都会重新加载模型）。
    """
    if embeddings is None:
        from app.index.vector_store import get_vector_store

        return get_vector_store().embeddings
    return embeddings


def _resolve_llm(llm):
    if llm is None:
        from app.llm.client import get_llm

        return get_llm()
    return llm


def verified_experiences(db, kb_id: str) -> List[Experience]:
    """用**调用方传入的 session** 取本库已验证经验（不关闭 session）。

    图和接口都可能有自己的事务，所以取数逻辑拆成两个：
      - `verified_experiences(db, kb_id)`：给已有 session 的调用方（图 2）
      - `fetch_verified(session_factory, kb_id)`：自己开关 session（脚本 / 单测）
    两者语义必须一致：只取本库、只取 verified。
    """
    return (
        db.query(Experience)
        .filter(
            Experience.kb_id == kb_id,
            Experience.status == ExperienceStatus.VERIFIED.value,
        )
        .all()
    )


def fetch_verified(session_factory, kb_id: str) -> List[Experience]:
    """取同一知识库下 status=verified 的经验（候选 / 驳回 / 过时都不参与比对）。"""
    if session_factory is None:
        from app.db.session import SessionLocal

        session_factory = SessionLocal
    db = session_factory()
    try:
        return verified_experiences(db, kb_id)
    finally:
        db.close()


def _empty_result() -> Dict[str, Any]:
    return {
        "relation": None,
        "target_experience_id": None,
        "similarity": None,
        "reason": "",
        "compare_version": COMPARE_VERSION,
        "compare_failed": False,
        "matches": [],
    }


def compare_against(
    candidate: Dict[str, Any],
    existing: List[Any],
    embeddings=None,
    llm=None,
    tau_low: Optional[float] = None,
    k: Optional[int] = None,
) -> Dict[str, Any]:
    """纯比对逻辑（不碰数据库）：候选 vs 一批已验证经验。

    candidate: {"title": ..., "scope": ..., "content": ...}
    existing : 任何带 .id / .title / .scope / .content 的对象（Experience 或测试替身）

    返回：
      relation              new / update / conflict / None（失败）
      target_experience_id  命中的经验 id（relation=new 或失败时为 None）
      similarity            命中者的相似度
      matches               每条被 LLM 判过的候选（留痕，Day 17 写进 evidence）
      compare_failed        True 表示嵌入/LLM 失败，relation 为 None
    """
    tau = settings.compare_tau_low if tau_low is None else tau_low
    top_k = settings.compare_candidate_k if k is None else k
    result = _empty_result()

    if not existing:
        result["relation"] = ExperienceRelation.NEW.value
        result["reason"] = "该知识库还没有已验证经验"
        return result

    try:
        embedder = _resolve_embeddings(embeddings)
        candidate_vec = embedder.embed_query(
            experience_text(candidate.get("title"), candidate.get("scope"),
                            candidate.get("content"))
        )
        existing_texts = [
            experience_text(e.title, e.scope, e.content) for e in existing
        ]
        existing_vecs = embedder.embed_documents(existing_texts)

        scored = [
            (cosine_similarity(candidate_vec, vec), exp, text)
            for exp, vec, text in zip(existing, existing_vecs, existing_texts)
        ]
        scored.sort(key=lambda item: item[0], reverse=True)

        above = [item for item in scored if item[0] >= tau][:top_k]
        if not above:
            result["relation"] = ExperienceRelation.NEW.value
            result["similarity"] = round(scored[0][0], 4)
            result["reason"] = f"最高相似度 {scored[0][0]:.3f} 低于阈值 {tau}"
            return result

        client = _resolve_llm(llm)
        best = None
        for similarity, exp, text in above:
            verdict = judge_content(
                experience_text(candidate.get("title"), candidate.get("scope"),
                                candidate.get("content")),
                text,
                client,
            )
            relation = derive_relation(verdict)
            result["matches"].append({
                "experience_id": exp.id,
                "similarity": round(similarity, 4),
                "relation": relation,
                "same_item": verdict.same_item,
                "content_relation": verdict.content_relation,
                "reason": verdict.reason,
            })
            # 优先级 conflict > update > new；同优先级取相似度最高
            key = (_PRIORITY[relation], similarity)
            if best is None or key > best["key"]:
                best = {
                    "key": key,
                    "relation": relation,
                    "experience_id": exp.id,
                    "similarity": similarity,
                    "reason": verdict.reason,
                }
    except Exception as e:  # noqa: BLE001
        # 失败绝不猜 new：交给 Day 17/25 当「待人工判断」
        result["relation"] = None
        result["target_experience_id"] = None
        result["compare_failed"] = True
        result["reason"] = f"比对失败：{type(e).__name__}: {e}"
        return result

    result["relation"] = best["relation"]
    result["similarity"] = round(best["similarity"], 4)
    result["reason"] = best["reason"]
    result["target_experience_id"] = (
        None if best["relation"] == ExperienceRelation.NEW.value
        else best["experience_id"]
    )
    return result


def compare_candidate(
    kb_id: str,
    candidate: Dict[str, Any],
    session_factory=None,
    embeddings=None,
    llm=None,
    tau_low: Optional[float] = None,
    k: Optional[int] = None,
) -> Dict[str, Any]:
    """取该库已验证经验 + 比对。本函数不写库（接线在 Day 17）。"""
    existing = fetch_verified(session_factory, kb_id)
    return compare_against(
        candidate, existing, embeddings=embeddings, llm=llm, tau_low=tau_low, k=k
    )
