"""离线评测接口（Day 36）：把 RAGAS 打分包一层 HTTP。

## 定位：**单次抽检**，不是批量实验

- `limit` 上限 5 题：每题要「生成回答 + RAGAS 打分」约 5–10 秒，一次请求控制在 1 分钟内；
- 批量（200 条那种）仍走 `experiments/eval_faithfulness.py`（并发 + 落文件 + 可复现）。

## 结果存哪

写进已有的 `evaluations` 表（Day 2 就建好的 9 张表之一），**不新增表**：

| 列 | 值 |
|---|---|
| `target_type` | `"question"`（原有取值是 qa_record / experience，这里扩展一个） |
| `target_id` | `f"{kb_id}|{qid}"`——把 kb 编进 target_id，报告就能按库过滤，不用加列 |
| `metric` | `faithfulness` / `answer_relevancy` |
| `tool` | `ragas` |

代价：`target_type="question"` 是设计文档没列的取值，已在设计文档 §6.4 注明；
收益是不用为一个抽检接口加一次迁移。

## 与「不污染 qa_records」的关系

打分用的是 `persist=False`（只问不记），所以不会往 `qa_records` / `knowledge_gaps` 里写东西——
Day 9 定的「评估不读开发库、也不往库里塞评估问答」这条没有破。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func

from app.config import PROJECT_ROOT
from app.db.models import Evaluation, KnowledgeBase
from app.db.session import SessionLocal
from app.prereview.scoring import get_metrics
from app.rag.qa import get_engine

router = APIRouter(prefix="/api", tags=["evaluation"])

SUPPORTED_METRICS = ("faithfulness", "answer_relevancy")
MAX_ITEMS_PER_RUN = 5
QUESTION_DIR = PROJECT_ROOT / "data" / "questions"


class EvalRunRequest(BaseModel):
    kb_id: str
    split: str = "test"
    limit: int = Field(3, ge=1, le=MAX_ITEMS_PER_RUN)
    metrics: List[str] = Field(default_factory=lambda: ["faithfulness"])
    top_k: int = 5


class EvalItemResult(BaseModel):
    qid: str
    question: str
    answer_status: str
    answer: str
    contexts: int = 0
    scores: Dict[str, Optional[float]] = {}
    error: Optional[str] = None


class EvalRunResponse(BaseModel):
    run_id: str
    kb_id: str
    split: str
    limit: int
    metrics: List[str]
    items: List[EvalItemResult]
    summary: Dict[str, dict]


class EvalReportResponse(BaseModel):
    metrics: List[dict]
    total_rows: int


def load_questions(split: str, limit: int) -> List[dict]:
    """从 data/questions/<split>.jsonl 取前 limit 条（与离线脚本同一个题库）。"""
    if split not in ("learn", "test"):
        raise HTTPException(status_code=400, detail="split 只能是 learn 或 test")
    path = QUESTION_DIR / f"{split}.jsonl"
    if not path.exists():
        raise HTTPException(status_code=400, detail=f"找不到题库：{path.name}")
    lines = path.read_text(encoding="utf-8").splitlines()
    items = [json.loads(line) for line in lines if line.strip()]
    return items[:limit]


def score_item(metrics: Dict, name: str, question: str, answer: str,
               contexts: List[str]) -> tuple:
    """给一条回答打分。返回 (score|None, error|None)。异常不外抛。"""
    metric = metrics.get(name)
    if metric is None:
        return None, f"不支持的指标：{name}"
    if name == "faithfulness" and not contexts:
        # 没有上下文（检索为空 / 全是经验）时 faithfulness 没有意义，不要造 0 分
        return None, "没有上下文，faithfulness 跳过"
    try:
        if name == "faithfulness":
            value = asyncio.run(metric.ascore(
                user_input=question, response=answer, retrieved_contexts=contexts))
        else:
            value = asyncio.run(metric.ascore(user_input=question, response=answer))
        return float(value.value), None
    except Exception as exc:  # noqa: BLE001 —— 单条失败不毁整次抽检
        return None, f"{name}: {type(exc).__name__}: {str(exc)[:120]}"


@router.post("/eval/run", response_model=EvalRunResponse)
def run_eval(req: EvalRunRequest):
    """对知识库做一次小样本离线评测（同步，最多 5 题）。"""
    unsupported = [m for m in req.metrics if m not in SUPPORTED_METRICS]
    if unsupported:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的指标：{unsupported}（可选 {list(SUPPORTED_METRICS)}）",
        )

    db = SessionLocal()
    try:
        if db.query(KnowledgeBase).filter(KnowledgeBase.id == req.kb_id).first() is None:
            raise HTTPException(status_code=404, detail=f"没有找到知识库：{req.kb_id}")
    finally:
        db.close()

    items = load_questions(req.split, req.limit)
    engine = get_engine()
    metrics = get_metrics()

    run_id = str(uuid.uuid4())
    results: List[EvalItemResult] = []
    rows: List[Evaluation] = []

    for item in items:
        res = engine.ask(
            req.kb_id, item["question"], top_k=req.top_k, persist=False, record_gap=False
        )
        contexts = [c for c in (res.get("contexts") or []) if c and c.strip()]
        scores: Dict[str, Optional[float]] = {}
        errors: List[str] = []
        for name in req.metrics:
            value, err = score_item(metrics, name, item["question"], res["answer"], contexts)
            scores[name] = value
            if err:
                errors.append(err)
            if value is not None:
                rows.append(Evaluation(
                    id=str(uuid.uuid4()),
                    target_type="question",
                    target_id=f"{req.kb_id}|{item['qid']}",
                    metric=name,
                    score=value,
                    tool="ragas",
                ))
        results.append(EvalItemResult(
            qid=item["qid"],
            question=item["question"],
            answer_status=res["answer_status"],
            answer=res.get("answer", ""),
            contexts=len(contexts),
            scores=scores,
            error="；".join(errors) or None,
        ))

    if rows:
        db = SessionLocal()
        try:
            db.add_all(rows)
            db.commit()
        finally:
            db.close()

    summary: Dict[str, dict] = {}
    for name in req.metrics:
        values = [r.scores.get(name) for r in results if r.scores.get(name) is not None]
        summary[name] = {
            "n": len(values),
            "mean": round(sum(values) / len(values), 4) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }

    return EvalRunResponse(
        run_id=run_id, kb_id=req.kb_id, split=req.split, limit=req.limit,
        metrics=req.metrics, items=results, summary=summary,
    )


@router.get("/eval/report", response_model=EvalReportResponse)
def eval_report(kb_id: Optional[str] = None, metric: Optional[str] = None):
    """按指标聚合历史评测分数（可按知识库 / 指标过滤）。

    数据来自 `evaluations` 里 `target_type="question"` 的行；没有分数的指标不会出现
    （宁缺勿造假分：打分为 None 的条目本来就没写行）。
    """
    db = SessionLocal()
    try:
        query = db.query(
            Evaluation.metric,
            func.count(Evaluation.id),
            func.avg(Evaluation.score),
            func.min(Evaluation.score),
            func.max(Evaluation.score),
            func.max(Evaluation.created_at),
        ).filter(Evaluation.target_type == "question")
        if kb_id:
            query = query.filter(Evaluation.target_id.like(f"{kb_id}|%"))
        if metric:
            query = query.filter(Evaluation.metric == metric)
        rows = query.group_by(Evaluation.metric).all()
        total = sum(int(r[1]) for r in rows)
        return EvalReportResponse(
            metrics=[
                {
                    "metric": r[0],
                    "n": int(r[1]),
                    "mean": round(float(r[2]), 4) if r[2] is not None else None,
                    "min": float(r[3]) if r[3] is not None else None,
                    "max": float(r[4]) if r[4] is not None else None,
                    "latest_at": r[5],
                }
                for r in rows
            ],
            total_rows=total,
        )
    finally:
        db.close()
