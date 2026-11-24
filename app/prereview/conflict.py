"""自动预审第一步：候选内容与现有文档片段的冲突检测（Day 22）。

本模块回答一个问题：**这条候选说法，与知识库里的文档片段矛盾吗？**
输出 `conflict / potential / none / failed`，供 Day 25 接进图 2 的 `auto_pre_review` 节点。

设计要点（与 Day 15 `app/experiences/compare.py` 一脉相承，见 `docs/adr/0009-*`）：

1. **模型只回答事实问题，「矛盾/一致/无关」由代码推导**
   模型输出 `same_item`（这段是否在说同一件事）与 `content_relation`（事实是否矛盾），
   代码映射成三分类。直接让模型给业务标签不稳，也没法单测。
   注：这里不复用 `compare.ContentVerdict` —— 那是「候选 vs 一条经验」的两值 schema，
   这里是「候选 vs 多段文档」的批量 schema，多一个「不确定」态。两套 schema 各自演进。

2. **一次调用判全部段落，不逐段调用**
   段数上限 `settings.conflict_max_chunks`（默认 8）。token 省数倍，
   而且模型能横向比较「哪一段才是同一件事」。风险是偷懒全标「无关」——
   用调参集上的分布验证（`experiments/eval_conflict.py`）。

3. **quote 是硬约束，不是装饰**
   prompt 里写死：判「矛盾」必须逐字摘出该段原文；代码再做一次子串校验，
   对不上就降级成「不确定」（→ `potential`）。这一条同时防幻觉、又给 Day 25 的审核台
   准备好「矛盾原文」。降级时保留 `original_relation` 供排查，不做静默修改。

4. **单位换算不算矛盾**（用户定的口径）
   「上限 240 元/月」与「30 元/天」是可换算的兼容表述，不是矛盾；
   但「30 元/天」与「25 元/天」是矛盾。prompt 里给了这一对正反例。

5. **检索取并集，不是替换**
   历史 `related_chunks`（当初被纠正的那些片段）∪ 用候选内容重新检索的 top-k。
   前者是「纠正针对的原文」，后者防「同一说法在别的小节也有」。按 chunk_id 去重、
   **按 chunk_id 稳定排序**——段序变了 prompt 就变，DeepSeek 的 SQLite 缓存全穿透，
   调参时会白烧一遍钱。

6. **失败不猜 none**
   LLM 连续失败 → `status=failed`，绝不退化成「没冲突」。和 `compare.py`
   「失败不猜 new」同一条原则：预审静默放行 = 污染知识库。Day 24 的指标里 failed 单独计数。

7. **本模块不写库**（纯函数 + 一个取数包装）。接线、落 `pre_review_status` 是 Day 25 的工作。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field

from app.config import settings

logger = logging.getLogger(__name__)

STATUS_CONFLICT = "conflict"
STATUS_POTENTIAL = "potential"
STATUS_NONE = "none"
STATUS_FAILED = "failed"

RELATION_CONTRADICT = "矛盾"
RELATION_CONSISTENT = "一致或补充"
RELATION_UNSURE = "不确定"

# quote 长度上限：超过它不降级（证据可能仍成立），只记 warning。
# 下限不设：像「500 元/晚」这种 8 字的短语就是最好的证据，逼它凑够长度只会引入噪声。
MAX_QUOTE_CHARS = 120


class ChunkVerdict(BaseModel):
    """模型对「候选 vs 某一段文档」的判断（只含事实，不含业务标签）。"""

    chunk_no: int = Field(description="第几段，对应【文档片段】里的编号，从 1 开始")
    same_item: bool = Field(
        description="这一段与候选是否在说同一件事（主体、属性、适用条件都一致）"
    )
    content_relation: Literal["矛盾", "一致或补充", "不确定"] = Field(
        description="仅 same_item=true 时有意义：两者的事实是否互相矛盾"
    )
    quote: str = Field(
        description="判「矛盾」时，必须逐字摘出该段中与候选矛盾的原文；其余情况留空串"
    )
    reason: str = Field(description="一句话理由，说明矛盾在哪")


class ConflictVerdict(BaseModel):
    """一次调用对全部段落的判断。缺段会被代码视为「不确定」。"""

    verdicts: List[ChunkVerdict] = Field(description="每段一条，覆盖所有给出编号的段落")


@dataclass
class ConflictResult:
    """冲突检测结果（不写库，交 Day 25 使用）。"""

    status: str
    verdicts: List[Dict[str, Any]] = field(default_factory=list)
    contradicting: List[Dict[str, Any]] = field(default_factory=list)
    related_chunks: List[str] = field(default_factory=list)
    reason: str = ""
    degraded: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    version: str = ""


SYSTEM_PROMPT = """你要判断「候选知识」与若干「文档片段」之间的事实关系。

对每一段，只回答两个事实问题：

1. same_item：把候选放进这一段，能不能对应到**具体条款**？
   - 先**定位**：这一段可能是表格或分档列举，先按候选的主体（谁/哪项政策）与适用条件
     （职级、城市、工龄、金额档等）找到对应的那一行/那一档，再拿它和候选比。
     能定位到具体条款 → same_item=true（**段落比候选宽不算问题**）。
   - 只有当这一段根本没有覆盖候选所问的主体、属性或适用条件时，才 same_item=false
     （同一话题但不同条款，如年假 vs 病假；或完全不相干的制度）；
   - **前提不同也不算同一事项**：如「正常晋升」vs「破格晋升」、「年终奖」vs「年薪构成」、
     「报销付款」vs「采购付款」——这些条款长得很像，但适用前提不一样，不要拿来互相比较。
   - 候选把两档合并成一句时，**逐档比**：交集内有任何一档冲突，就算矛盾。

2. content_relation（仅 same_item=true 时有意义）：
   - 矛盾：定位到的条款与候选的数值、期限、审批层级或适用条件互相冲突
   - 一致或补充：不冲突（重复、补充细节、或换个说法）
   - 不确定：**仅当**说的是同一件事、但这一段信息不足以判断冲突时才用
     （例如候选给的是百分比、片段给的是倍数，且片段内没有换算所需的信息）。
     不确定**不是回避手段**：能依据这一段给出明确结论时，必须给明确结论。

量纲与边界（这些**不是**矛盾）：
- 费率与上限可以并存：「每天 30 元」与「每月上限 240 元」不矛盾（除非上限低于一天的标准）。
- 片段内可换算的算兼容：「500 元/晚」与「3 晩共 1500 元」一致。
- 边界值算一致：「不超过 3 天」与「3 天」一致；「至少 3 天」与「2 天」才矛盾。
- 百分比与倍数、工作日与自然日，**片段内无法换算时判「不确定」**，不要判矛盾。

硬规则（quote）：
- 判「矛盾」时必须在 quote 里摘出**冲突所在的那一句原文**：必须是该段中**连续**的一小段
  （能定位即可，不要整段粘贴，不要把两句拼起来），不得改写、不得跨段。
- 摘不出来就不许判「矛盾」，改成「不确定」。
- reason 只能依据**该段自己的原文**，不得引入其他段落、其他制度的信息；
  拿不准就不写理由，不要编。
- **不同制度的相似条款不是同一事项**：例如「差旅报销时限」与「采购付款时间」、
  「办公用品审批」与「采购审批」，虽然都涉及钱和审批，但不是同一件事，不要拿来互相比较。
- 只能依据给出的片段判断，不要补充片段以外的常识或别的制度。
- 每一段都要给一条判断，不要漏段。
- 输出中文。"""


def compute_conflict_version(prompt: str) -> str:
    """规则版本：改了 prompt 自动变（Day 25 落库、Day 24 排查误判时用）。"""
    digest = hashlib.sha256(prompt.encode("utf-8"))
    return f"conflict-v1:{digest.hexdigest()[:8]}"


CONFLICT_VERSION = compute_conflict_version(SYSTEM_PROMPT)


# ---------------- 纯函数：渲染 / 归一 / 聚合 ----------------


def render_chunks(chunks: List[Dict[str, Any]]) -> str:
    """把段落渲染成带编号的文本。编号从 1 开始，与模型返回的 chunk_no 对齐。"""
    blocks = []
    for i, chunk in enumerate(chunks, 1):
        header = (chunk.get("header_path") or "").strip()
        content = (chunk.get("content") or "").strip()
        blocks.append(f"【第 {i} 段】{header}\n{content}".strip())
    return "\n\n".join(blocks)


def _strip_ws(text: str) -> str:
    return "".join((text or "").split())


def normalize_verdicts(
    chunks: List[Dict[str, Any]], verdicts: List[ChunkVerdict]
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """把模型输出对齐到段落，并做 quote 校验。

    返回 (rows, degraded, warnings)：
      rows     每段一行（含 chunk_id / same_item / content_relation / quote / reason）
      degraded 被降级或被补位的段落（Day 25 审核台、Day 24 排查用）
      warnings 不影响结论但值得知道的异常（越界编号、同段多条、same_item=false 却报矛盾）
    """
    warnings: List[str] = []
    degraded: List[Dict[str, Any]] = []
    by_no: Dict[int, ChunkVerdict] = {}
    for v in verdicts or []:
        if v.chunk_no in by_no:
            warnings.append(f"模型对第 {v.chunk_no} 段给了多条判断，取第一条")
            continue
        by_no[v.chunk_no] = v
    for no in sorted(by_no):
        if no < 1 or no > len(chunks):
            warnings.append(f"模型返回了越界编号 {no}（共 {len(chunks)} 段），已忽略")
            by_no.pop(no, None)

    rows: List[Dict[str, Any]] = []
    for i, chunk in enumerate(chunks, 1):
        chunk_id = chunk.get("chunk_id") or chunk.get("id") or ""
        if not chunk_id:
            warnings.append(f"第 {i} 段没有 chunk_id（取数包装应保证有，手工造数据时容易踩）")
        row: Dict[str, Any] = {
            "chunk_no": i,
            "chunk_id": chunk_id,
            "same_item": False,
            "content_relation": RELATION_UNSURE,
            "original_relation": RELATION_UNSURE,
            "quote": "",
            "reason": "",
            "degraded": False,
        }
        v = by_no.get(i)
        if v is None:
            row["reason"] = "模型未给出该段判断，按不确定处理"
            row["degraded"] = True
            degraded.append({"chunk_id": chunk_id, "why": "缺段"})
            rows.append(row)
            continue

        row.update(
            same_item=bool(v.same_item),
            content_relation=v.content_relation,
            original_relation=v.content_relation,
            quote=(v.quote or "").strip(),
            reason=(v.reason or "").strip(),
        )
        if not v.same_item and v.content_relation == RELATION_CONTRADICT:
            warnings.append(
                f"第 {i} 段 same_item=false 却报「矛盾」，按「无关」处理"
            )
            row["content_relation"] = RELATION_CONSISTENT
            row["reason"] = f"无关（模型原报矛盾）：{row['reason']}"
        elif v.same_item and v.content_relation == RELATION_CONTRADICT:
            quote = row["quote"]
            if not _strip_ws(quote):
                row["content_relation"] = RELATION_UNSURE
                row["degraded"] = True
                degraded.append({"chunk_id": chunk_id, "why": "报矛盾但未给原文片段"})
            elif _strip_ws(quote) not in _strip_ws(chunk.get("content") or ""):
                # 子串校验失败：几乎可以肯定是模型改写或编造了原文
                row["content_relation"] = RELATION_UNSURE
                row["degraded"] = True
                degraded.append({"chunk_id": chunk_id, "why": "quote 不是该段原文"})
            elif len(_strip_ws(quote)) > MAX_QUOTE_CHARS:
                # 不降级（证据本身成立），只提醒：Day 25 审核台要显示「矛盾原文」，整段贴没用
                warnings.append(
                    f"第 {i} 段 quote 有 {len(_strip_ws(quote))} 字，疑似整段粘贴；"
                    "应只摘冲突所在的那一句"
                )
        rows.append(row)
    return rows, degraded, warnings


def aggregate(
    rows: List[Dict[str, Any]],
    related_chunks: List[str],
    degraded: Optional[List[Dict[str, Any]]] = None,
    warnings: Optional[List[str]] = None,
    version: str = CONFLICT_VERSION,
) -> ConflictResult:
    """按固定规则推导 status（纯函数，不给 LLM 决定）。

    任一段明确矛盾 → conflict；
    否则只要有「不确定」/ 降级 / 缺段 → potential；
    否则 none。
    """
    degraded = degraded or []
    warnings = warnings or []
    contradicting = [
        {"chunk_id": r["chunk_id"], "quote": r["quote"], "reason": r["reason"]}
        for r in rows
        if r["same_item"]
        and r["content_relation"] == RELATION_CONTRADICT
        and not r["degraded"]
    ]
    if contradicting:
        return ConflictResult(
            status=STATUS_CONFLICT,
            verdicts=rows,
            contradicting=contradicting,
            related_chunks=related_chunks,
            reason=f"{len(contradicting)} 处与文档明确矛盾",
            degraded=degraded,
            warnings=warnings,
            version=version,
        )
    unsure = [
        r for r in rows
        if r["same_item"] and r["content_relation"] == RELATION_UNSURE
    ]
    if unsure or degraded:
        return ConflictResult(
            status=STATUS_POTENTIAL,
            verdicts=rows,
            related_chunks=related_chunks,
            reason=f"{len(unsure)} 段同事项但判断不确定，交人工",
            degraded=degraded,
            warnings=warnings,
            version=version,
        )
    return ConflictResult(
        status=STATUS_NONE,
        verdicts=rows,
        related_chunks=related_chunks,
        reason="未发现与文档矛盾",
        degraded=degraded,
        warnings=warnings,
        version=version,
    )


# ---------------- 调用包装 ----------------


def _resolve_llm(llm):
    if llm is None:
        from app.llm.client import get_llm

        return get_llm()
    return llm


def judge_chunks(
    candidate_text: str, chunks: List[Dict[str, Any]], llm
) -> ConflictVerdict:
    """一次调用判断全部段落。DeepSeek 必须 function_calling（默认 json_schema 会 400）。"""
    prompt = ChatPromptTemplate.from_messages([
        ("system", SYSTEM_PROMPT),
        ("human", "【候选知识】\n{candidate}\n\n【文档片段】\n{chunks}"),
    ])
    chain = prompt | llm.with_structured_output(ConflictVerdict, method="function_calling")
    result = chain.invoke(
        {"candidate": candidate_text, "chunks": render_chunks(chunks)}
    )
    if result is None:
        raise RuntimeError("结构化输出返回空结果")
    return result


def detect_conflict(
    candidate_text: str,
    chunks: List[Dict[str, Any]],
    llm=None,
    max_attempts: int = 3,
) -> ConflictResult:
    """冲突检测主入口（纯计算，不写库）。

    chunks 应由 `retrieve_chunks()` 给出（已去重、已排序）。
    空检索 → none（reason 写明「不适用」，与「有段落但都无关」区分开）。
    LLM 连续失败 → failed，绝不退化成 none。
    """
    related = [c.get("chunk_id") or c.get("id") or "" for c in chunks]
    if not chunks:
        return ConflictResult(
            status=STATUS_NONE,
            related_chunks=[],
            reason="无相关文档，冲突检测不适用",
            version=CONFLICT_VERSION,
        )

    llm = _resolve_llm(llm)
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        try:
            verdict = judge_chunks(candidate_text, chunks, llm)
        except Exception as exc:  # noqa: BLE001 —— 任何调用失败都算 failed，不猜结论
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("冲突检测第 %s/%s 次调用失败：%s", attempt, max_attempts, last_error)
            continue
        rows, degraded, warnings = normalize_verdicts(chunks, verdict.verdicts)
        return aggregate(rows, related, degraded, warnings)

    return ConflictResult(
        status=STATUS_FAILED,
        related_chunks=related,
        reason=f"冲突检测调用失败（{max_attempts} 次）：{last_error}",
        version=CONFLICT_VERSION,
    )


# ---------------- 取数包装 ----------------


def _chunk_dict(chunk_id: str, content: str, header_path: str, document_id: str,
                similarity: Optional[float]) -> Dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "content": content or "",
        "header_path": header_path or "",
        "document_id": document_id or "",
        "similarity": similarity,
    }


def retrieve_chunks(
    kb_id: str,
    candidate_text: str,
    related_chunk_ids: Optional[List[str]] = None,
    top_k: Optional[int] = None,
    max_chunks: Optional[int] = None,
    vector_store=None,
) -> List[Dict[str, Any]]:
    """取候选要对照的文档片段：新检索 ∪ 历史 related_chunks，去重后按 chunk_id 稳定排序。

    优先级：先用候选内容检索（最相关），再用历史 related_chunks 补位，
    截断到 `settings.conflict_max_chunks` 段后**按 chunk_id 排序**（保证 prompt 稳定）。
    取不到内容的 id（已删除 / 旧版本）跳过并记 warning，不抛异常。
    """
    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()
    top_k = settings.conflict_top_k if top_k is None else top_k
    max_chunks = settings.conflict_max_chunks if max_chunks is None else max_chunks

    ordered: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def push(chunk: Dict[str, Any]) -> None:
        cid = chunk["chunk_id"]
        if not cid or cid in seen:
            return
        seen.add(cid)
        ordered.append(chunk)

    for hit in vector_store.search(kb_id, candidate_text, top_k=top_k) or []:
        meta = hit.get("metadata") or {}
        push(_chunk_dict(
            hit.get("id", ""),
            hit.get("content", ""),
            hit.get("header_path", ""),
            meta.get("document_id", ""),
            hit.get("similarity"),
        ))

    pending = [cid for cid in (related_chunk_ids or []) if cid and cid not in seen]
    if pending:
        collection = vector_store.get_or_create_collection(kb_id)
        got = collection.get(ids=pending)
        by_id: Dict[str, Dict[str, Any]] = {}
        ids = got.get("ids") or []
        documents = got.get("documents") or []
        metadatas = got.get("metadatas") or []
        for i, cid in enumerate(ids):
            meta = metadatas[i] if i < len(metadatas) and metadatas[i] else {}
            by_id[cid] = _chunk_dict(
                cid,
                documents[i] if i < len(documents) else "",
                meta.get("header_path", ""),
                meta.get("document_id", ""),
                None,
            )
        missing = [cid for cid in pending if cid not in by_id]
        if missing:
            logger.warning(
                "related_chunks 里有 %s 个 id 取不到正文（已删除/旧版本？），已跳过：%s",
                len(missing), missing[:5],
            )
        for cid in pending:  # 保持调用方给的顺序（原始检索排名）
            if cid in by_id:
                push(by_id[cid])

    selected = ordered[:max_chunks]
    selected.sort(key=lambda c: c["chunk_id"])
    return selected
