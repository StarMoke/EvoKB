"""Day 36：离线评测接口（POST /api/eval/run + GET /api/eval/report）。

口径：
- 只做**单次抽检**（limit ≤ 5），批量仍走 experiments/eval_faithfulness.py；
- 打分用 `persist=False`，**不往 qa_records / knowledge_gaps 里写东西**；
- 没有上下文的 faithfulness 不造 0 分（记 None + 原因）；
- 分数写 `evaluations`，`target_id = "{kb_id}|{qid}"`，报告可按库过滤。

RAGAS 与引擎全部用假对象，不打网络、不加载模型。
"""


import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import eval as eval_module
from app.db.models import Base, Evaluation, KnowledgeBase, QARecord
from app.main import app

client = TestClient(app)


class FakeValue:
    def __init__(self, value):
        self.value = value


class FakeMetric:
    def __init__(self, value):
        self.value = value
        self.calls = []

    async def ascore(self, **kwargs):
        self.calls.append(kwargs)
        return FakeValue(self.value)


class FakeEngine:
    def __init__(self, answer="一线城市 500 元/晚 [1]。", status="full", contexts=("ctx1",)):
        self.answer = answer
        self.status = status
        self.contexts = list(contexts)
        self.asked = []

    def ask(self, kb_id, question, top_k=5, **kwargs):
        self.asked.append({"kb_id": kb_id, "question": question, "top_k": top_k, **kwargs})
        return {"answer": self.answer, "answer_status": self.status,
                "contexts": self.contexts, "citations": []}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'eval.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(eval_module, "SessionLocal", factory)
    db = factory()
    try:
        db.add(KnowledgeBase(id="kb1", name="测试库"))
        db.commit()
    finally:
        db.close()

    fake_engine = FakeEngine()
    metrics = {"faithfulness": FakeMetric(0.8), "answer_relevancy": FakeMetric(0.6)}
    monkeypatch.setattr(eval_module, "get_engine", lambda: fake_engine)
    monkeypatch.setattr(eval_module, "get_metrics", lambda: metrics)
    return factory, fake_engine, metrics


def test_run_eval_scores_and_persists(env):
    factory, fake_engine, _ = env
    resp = client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "learn", "limit": 2, "metrics": ["faithfulness"],
    })
    assert resp.status_code == 200
    body = resp.json()

    assert body["limit"] == 2 and body["split"] == "learn"
    assert len(body["items"]) == 2
    assert body["summary"]["faithfulness"]["n"] == 2
    assert body["summary"]["faithfulness"]["mean"] == 0.8
    # 只问不记：不产生 qa_records / gaps
    assert fake_engine.asked[0]["persist"] is False
    assert fake_engine.asked[0]["record_gap"] is False

    db = factory()
    try:
        assert db.query(QARecord).count() == 0
        rows = db.query(Evaluation).filter(Evaluation.target_type == "question").all()
        assert len(rows) == 2
        assert all(r.target_id.startswith("kb1|") for r in rows)
        assert all(r.metric == "faithfulness" and r.tool == "ragas" for r in rows)
    finally:
        db.close()


def test_run_eval_skips_faithfulness_without_contexts(env, monkeypatch):
    _, fake_engine, _ = env
    fake_engine.contexts = []          # 检索为空
    body = client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "learn", "limit": 1, "metrics": ["faithfulness"],
    }).json()

    assert body["summary"]["faithfulness"] == {"n": 0, "mean": None, "min": None, "max": None}
    assert "没有上下文" in (body["items"][0]["error"] or "")


def test_run_eval_two_metrics(env):
    body = client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "learn", "limit": 1,
        "metrics": ["faithfulness", "answer_relevancy"],
    }).json()
    assert body["summary"]["faithfulness"]["mean"] == 0.8
    assert body["summary"]["answer_relevancy"]["mean"] == 0.6


def test_run_eval_validation(env):
    assert client.post("/api/eval/run", json={"kb_id": "nope"}).status_code == 404
    assert client.post("/api/eval/run", json={
        "kb_id": "kb1", "metrics": ["nonsense"]}).status_code == 400
    assert client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "whatever"}).status_code == 400
    # limit 上限 5：限制了就不会一次卡住一分钟
    assert client.post("/api/eval/run", json={"kb_id": "kb1", "limit": 99}).status_code == 422


def test_report_aggregates_and_filters(env):
    client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "learn", "limit": 2, "metrics": ["faithfulness"]})
    client.post("/api/eval/run", json={
        "kb_id": "kb1", "split": "learn", "limit": 1, "metrics": ["faithfulness"]})

    body = client.get("/api/eval/report", params={"kb_id": "kb1"}).json()
    assert body["total_rows"] == 3
    assert len(body["metrics"]) == 1
    entry = body["metrics"][0]
    assert entry["metric"] == "faithfulness"
    assert entry["n"] == 3 and entry["mean"] == 0.8

    # 按指标过滤：不存在的指标返回空
    empty = client.get("/api/eval/report", params={"metric": "answer_relevancy"}).json()
    assert empty["total_rows"] == 0 and empty["metrics"] == []

    # 按库过滤：别的库看不到
    other = client.get("/api/eval/report", params={"kb_id": "kb2"}).json()
    assert other["total_rows"] == 0
