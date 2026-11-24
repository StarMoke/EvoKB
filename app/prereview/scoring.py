"""自动预审第三步：RAGAS 打分（Day 23）——**只做排序，绝不参与 block**。

两个指标：

| 指标 | 衡量 | 用途 |
|---|---|---|
| `faithfulness` | 答复是否忠于给出的片段 | 排序（分数高的先看） |
| `answer_relevancy` | 答复是否切题 | 排序 |

**为什么不进 block 条件**（设计 §4.4）：缺口类纠正没有可对照的文档上下文，
faithfulness 天然偏低；拿它当 block 条件会误伤正确的缺口类纠正，抬高误拦率。
它只是「审核台的排序信号」。

配置严格照 ADR 0001 的实测结论：
- `llm_factory(..., mode=instructor.Mode.TOOLS)`（DeepSeek 用 TOOLS 稳定）；
- `AnswerRelevancy(strictness=3)`；
- 嵌入必须用 `ragas.embeddings.HuggingFaceEmbeddings`（ragas 0.4 拒绝 LangChain 包装器，
  所以评测时会**再加载一份** bge 模型 —— 内存与时间都翻倍，这是已知代价）。

本模块不写库：`build_evaluation_rows()` 只把分数整理成 `evaluations` 表要的形状，
带 `experience_id` 落库是 Day 25 接线的事。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Optional, Sequence

from app.config import settings

RAGAS_TOOL = "ragas"
METRIC_FAITHFULNESS = "faithfulness"
METRIC_ANSWER_RELEVANCY = "answer_relevancy"
STRICTNESS = 3  # ADR 0001 实测值

_metrics_cache: Optional[Dict[str, Any]] = None


def _build_llm():
    import instructor
    import openai
    from ragas.llms import llm_factory

    client = openai.AsyncOpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
    return llm_factory(
        settings.llm_model, provider="openai", client=client, mode=instructor.Mode.TOOLS
    )


def get_metrics() -> Dict[str, Any]:
    """构建（并缓存）RAGAS 指标对象。嵌入模型加载慢，进程内只建一次。"""
    global _metrics_cache
    if _metrics_cache is not None:
        return _metrics_cache

    # 本机连不上 HuggingFace，走本地缓存（与 spike_ragas.py 同口径）
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from ragas.embeddings import HuggingFaceEmbeddings as RagasEmbeddings
    from ragas.metrics.collections import AnswerRelevancy, Faithfulness

    llm = _build_llm()
    embeddings = RagasEmbeddings(model=settings.embedding_model, device="cpu")
    _metrics_cache = {
        "faithfulness": Faithfulness(llm=llm),
        "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=embeddings, strictness=STRICTNESS),
    }
    return _metrics_cache


async def score_candidate(
    question: str, answer: str, contexts: Sequence[str]
) -> Dict[str, Any]:
    """给一条候选打分。**任何异常都只记录，不抛出**（Day 24 要把失败单独计数）。

    返回：{"faithfulness": float|None, "answer_relevancy": float|None, "error": str|None}
    """
    result: Dict[str, Any] = {
        METRIC_FAITHFULNESS: None,
        METRIC_ANSWER_RELEVANCY: None,
        "error": None,
    }
    ctx = [c for c in (contexts or []) if c and c.strip()]
    metrics = get_metrics()

    errors: List[str] = []
    if ctx:
        try:
            value = await metrics[METRIC_FAITHFULNESS].ascore(
                user_input=question, response=answer, retrieved_contexts=ctx
            )
            result[METRIC_FAITHFULNESS] = float(value.value)
        except Exception as exc:  # noqa: BLE001 —— 打分失败不能毁掉整批
            errors.append(f"faithfulness: {type(exc).__name__}: {str(exc)[:120]}")
    else:
        errors.append("faithfulness: 没有上下文（缺口类常见），跳过")

    try:
        value = await metrics[METRIC_ANSWER_RELEVANCY].ascore(user_input=question, response=answer)
        result[METRIC_ANSWER_RELEVANCY] = float(value.value)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"answer_relevancy: {type(exc).__name__}: {str(exc)[:120]}")

    result["error"] = "；".join(errors) or None
    return result


def score_candidate_sync(
    question: str, answer: str, contexts: Sequence[str]
) -> Dict[str, Any]:
    """同步包装（脚本 / 单测用；批量请用 asyncio，别在循环里反复 run）。"""
    return asyncio.run(score_candidate(question, answer, contexts))


def ranking_key(scores: Dict[str, Any]) -> tuple:
    """排序用的键：faithfulness 优先，缺失的沉底。

    预审要求「高分先看」，所以用负数让它升序排时高分在前。
    """
    faith = scores.get(METRIC_FAITHFULNESS)
    relevancy = scores.get(METRIC_ANSWER_RELEVANCY)
    return (
        1 if faith is None else 0,
        -(faith or 0.0),
        1 if relevancy is None else 0,
        -(relevancy or 0.0),
    )


def build_evaluation_rows(candidate_id: str, scores: Dict[str, Any]) -> List[Dict[str, Any]]:
    """整理成 `evaluations` 表要的形状（Day 25 带上 experience_id 落库）。

    没有分数的指标不写行 —— 宁缺勿造假分（Day 24 统计时也要能区分「没打分」与「0 分」）。
    """
    rows: List[Dict[str, Any]] = []
    for metric in (METRIC_FAITHFULNESS, METRIC_ANSWER_RELEVANCY):
        value = scores.get(metric)
        if value is None:
            continue
        rows.append({
            "target_type": "experience",
            "target_id": candidate_id,
            "metric": metric,
            "score": float(value),
            "tool": RAGAS_TOOL,
        })
    return rows
