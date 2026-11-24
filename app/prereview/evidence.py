"""自动预审第二步：证据核对（Day 23）。

回答的问题：**这条纠正的"证据"站得住吗？**

| 规则 | 查什么 | 为什么 |
|---|---|---|
| R1 悬空证据 | `related_chunks` 非空且至少 1 条可取正文 | 片段被删/换版就无法核对 |
| R2 张冠李戴 | 三角校验（仅诊断字段） | **不拦、也不提醒**（实测精度 0.58 / 召回 0.32） |
| R3 无效纠正 | 纠正文与原问题重复度 ≥0.85 | 「原话再说一遍」不是纠正 |

**R2 为什么是单向的（能证明清白就放行）**：
关键字交集版本在调参集上误伤 13/121（11%），而被误伤的恰好是质量最高的写法（只给结论、
不重复问题里的主题词）；换嵌入相似度也分不干净（正常 0.485~，构造的答非所问 ~0.468，
可分区间 0.017）。根因是**参照物选错了**：真正共享词汇的是「纠正文 vs 它针对的文档片段」，
不是「纠正文 vs 原问题」。所以改成三角校验，且只允许「通过」、不允许「不通过」：
单向规则的错误是假阴性，不抬高误拦率；双向规则一判错就直接进误拦指标。

不调 LLM（嵌入是本地模型）：RAGAS 打分在 `scoring.py`，冲突检测在 `conflict.py`。
**本模块不写库**（接线是 Day 25 的工作）。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.config import settings  # noqa: F401  （保留：本模块只读配置，不写库）

# 内容词：汉字 2-gram（去停用 gram）+ 数字串。仅作诊断记录，不再是拦截依据。
# 不用分词器：项目不引入新依赖。
_STOP_BIGRAMS = {
    "公司", "咱们", "我们", "员工", "一下", "什么", "怎么", "多少", "是不", "不是",
    "可以", "需要", "应该", "是否", "有没", "没有", "这个", "那个", "的话", "请问",
    "规定", "具体", "一般", "现在", "目前", "的标", "准是", "吗？",
}
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_NUM = re.compile(r"\d+(?:\.\d+)?")

# 职务/职级词表：三角校验的锚定词。数字 + 职务是最可靠的「同一事项」证据。
RANKS = (
    "直属上级", "部门经理", "部门总监", "部门负责人", "主管", "经理", "总监",
    "总经理", "副总裁", "董事会", "HRBP", "导师",
)

# 与原问题的重复度上限：超过它说明「只是把问题复述一遍」，够不上纠正
MAX_REPEAT_RATIO = 0.85
# 相似度地板值：只有「与问题、与片段都低于它」才提醒（依据见 ADR 0010 §2.3）
SIM_FLOOR = 0.55


@dataclass
class EvidenceResult:
    """证据核对结果（不写库，交 Day 25 使用）。

    `passed` 只由 R1/R3 决定；R2（张冠李戴）默认只进 `warnings`（见 ADR 0010）。
    """

    passed: bool
    failures: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    detail: Dict[str, Any] = field(default_factory=dict)

    def reasons(self) -> str:
        return "；".join(f["why"] for f in self.failures)

    def warning_text(self) -> str:
        return "；".join(w["why"] for w in self.warnings)


def content_words(text: str) -> set[str]:
    """汉字 2-gram（去停用 gram）+ 数字串。仅作诊断记录，不再当拦截依据。"""
    flat = "".join(_CJK_RUN.findall(text or ""))
    bigrams = {flat[i:i + 2] for i in range(len(flat) - 1)}
    return (bigrams - _STOP_BIGRAMS) | set(_NUM.findall(text or ""))


def anchors(text: str) -> set[str]:
    """可锚定的硬信息：数字（金额/天数/百分比）+ 职务词。

    这是三角校验的第一道、也是最可靠的一道。纠正文里出现「5000」「部门总监」这种硬信息，
    只要它们同时出现在原问题或被纠正的片段里，就能证明这条纠正在讲同一件事，不必再比语义。
    """
    return set(_NUM.findall(text or "")) | {r for r in RANKS if r in (text or "")}


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return 0.0 if not na or not nb else dot / (na * nb)


def _resolve_embeddings(embeddings):
    """惰性取共享 VectorStore 的嵌入（不重复加载模型），与 compare.py 同口径。"""
    if embeddings is not None:
        return embeddings
    from app.index.vector_store import get_vector_store

    return get_vector_store().embeddings


def check_evidence(
    origin: str,
    correction: str,
    related_chunk_ids: Optional[Sequence[str]] = None,
    chunk_loader: Optional[Callable[[Sequence[str]], Dict[str, str]]] = None,
    kb_id: Optional[str] = None,
    embeddings=None,
) -> EvidenceResult:
    """三条规则一起查。

    `chunk_loader` 给了就不碰向量库（测试与离线用）；否则按 `kb_id` 从向量集合取正文。
    `embeddings` 只在三角校验需要算相似度时才用（惰性加载），单测注入假对象。
    """
    failures: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    detail: Dict[str, Any] = {}
    ids = [cid for cid in (related_chunk_ids or []) if cid]
    detail["related_chunk_count"] = len(ids)
    found: Dict[str, str] = {}

    # ---- R1 悬空证据（数据完整性问题，不是「候选错」）----
    if not ids:
        failures.append({"rule": "R1", "kind": "integrity",
                         "why": "没有关联片段（related_chunks 为空），无从核对"})
        detail["resolved_chunks"] = 0
    else:
        loader = chunk_loader or _load_chunks_from_store(kb_id)
        found = loader(ids)
        detail["resolved_chunks"] = len(found)
        if not found:
            failures.append({
                "rule": "R1",
                "kind": "integrity",
                "why": f"{len(ids)} 条关联片段都取不到正文（已删除或旧版本？），无从核对",
            })

    # ---- R2 张冠李戴：三角校验，单向（能证明清白就放行，证明不了只提醒）----
    shared = sorted(content_words(origin) & content_words(correction))
    detail["shared_words"] = shared
    chunk_anchors: set[str] = set()
    for text in found.values():
        chunk_anchors |= anchors(text)
    anchor_hit = sorted(anchors(correction) & (anchors(origin) | chunk_anchors))
    detail["anchors"] = anchor_hit
    verdict = "anchor" if anchor_hit else None
    if verdict is None:
        # 锚定不了，才退化到相似度。**注意方向**：
        # 实测（experiments/evidence_negative_swap.py）「更像片段而非问题」这个相对判据对
        # 负样本几乎总成立（问题换掉了，sim_q 自然低），正样本反而更容易被判 suspect，
        # 正的精度 0.26 / 召回 0.08。所以这里只用一个保守条件：
        # **与问题和片段都不像**（双方都低于地板值）才提醒，其余一律按「无法证实」静默放过。
        emb = _resolve_embeddings(embeddings)
        vec = emb.embed_query(correction)
        sim_q = _cosine(vec, emb.embed_query(origin))
        sim_doc = max(
            (_cosine(vec, emb.embed_query(text)) for text in found.values()), default=None
        )
        detail["sim_q"] = round(sim_q, 3)
        detail["sim_doc"] = None if sim_doc is None else round(sim_doc, 3)
        if sim_doc is not None and sim_doc > sim_q:
            verdict = "closer_to_doc"
        if sim_q < SIM_FLOOR and (sim_doc is None or sim_doc < SIM_FLOOR):
            verdict = None  # 落到 suspect
    # 注意：suspect 只写进 detail，**不产生 warning**。
    # 依据（experiments/evidence_negative_swap.py，121 组换 qid 负样本）：
    # 精度 0.58 / 召回 0.32，且 23% 的合法纠正会落到 suspect —— 当提醒也是噪声。
    detail["r2_verdict"] = verdict or "suspect"

    # ---- R3 无效纠正 ----
    ratio = difflib.SequenceMatcher(
        None, "".join((origin or "").split()), "".join((correction or "").split())
    ).ratio()
    detail["repeat_ratio"] = round(ratio, 3)
    if ratio >= MAX_REPEAT_RATIO:
        failures.append({
            "rule": "R3",
            "why": f"纠正与原问题重复度 {ratio:.2f}，等于没有给出新说法",
        })

    return EvidenceResult(passed=not failures, failures=failures, warnings=warnings,
                          detail=detail)


def _load_chunks_from_store(kb_id: Optional[str]):
    """取数包装：默认从当前知识库的向量集合按 id 取正文。"""

    def _loader(ids: Sequence[str]) -> Dict[str, str]:
        from app.index.vector_store import get_vector_store

        if not kb_id:
            return {}
        store = get_vector_store()
        collection = store.get_or_create_collection(kb_id)
        got = collection.get(ids=list(ids))
        out: Dict[str, str] = {}
        for i, cid in enumerate(got.get("ids") or []):
            docs = got.get("documents") or []
            if i < len(docs) and docs[i]:
                out[cid] = docs[i]
        return out

    return _loader
