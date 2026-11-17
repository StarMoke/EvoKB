"""GET /api/kb（问答页用它选知识库）与 /api/ask 新增的 low_confidence 字段

用临时数据库，不碰真实数据；ask 用假引擎。
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import kb as kb_module
from app.api import qa as qa_api
from app.config import settings
from app.db.models import Base, Document, KnowledgeBase
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'kb.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(kb_module, "SessionLocal", factory)
    return factory


def _add_kb(factory, kb_id, name, created_at, docs=0, description=None):
    session = factory()
    session.add(KnowledgeBase(id=kb_id, name=name, description=description, created_at=created_at))
    for i in range(docs):
        session.add(Document(id=f"{kb_id}-d{i}", kb_id=kb_id, name=f"{i}.md"))
    session.commit()
    session.close()


def test_list_kbs_empty(db):
    resp = client.get("/api/kb")
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_kbs_returns_counts_and_orders_by_creation_time(db):
    _add_kb(db, "new", "新库", "2026-11-15T00:00:00", docs=1)
    _add_kb(db, "old", "老库", "2026-11-01T00:00:00", docs=3, description="语料")
    _add_kb(db, "empty", "空库", "2026-11-10T00:00:00")

    body = client.get("/api/kb").json()

    assert [k["kb_id"] for k in body] == ["old", "empty", "new"]
    assert {k["kb_id"]: k["document_count"] for k in body} == {"old": 3, "empty": 0, "new": 1}
    assert body[0] == {"kb_id": "old", "name": "老库", "description": "语料", "document_count": 3}
    assert body[1]["description"] == ""  # 数据库里是 NULL，接口返回空串


def test_create_then_list_roundtrip(db):
    created = client.post("/api/kb", json={"name": "新建的库"}).json()
    listed = client.get("/api/kb").json()
    assert [k["kb_id"] for k in listed] == [created["kb_id"]]


class FakeEngine:
    def __init__(self, confidence):
        self.confidence = confidence

    def ask(self, kb_id, question, top_k=5):
        return {"answer": "x", "citations": [], "confidence": self.confidence,
                "is_gap": False, "answer_status": "full", "record_id": "r-1"}


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [(0, True), (61, True), (62, False), (63, False), (100, False)],
)
def test_low_confidence_flag_follows_the_configured_threshold(monkeypatch, confidence, expected):
    monkeypatch.setattr(settings, "low_confidence_threshold", 62)
    monkeypatch.setattr(qa_api, "get_engine", lambda: FakeEngine(confidence))
    body = client.post("/api/ask", json={"kb_id": "k", "question": "q"}).json()
    assert body["low_confidence"] is expected


def test_threshold_is_configurable(monkeypatch):
    monkeypatch.setattr(settings, "low_confidence_threshold", 90)
    monkeypatch.setattr(qa_api, "get_engine", lambda: FakeEngine(80))
    assert client.post("/api/ask", json={"kb_id": "k", "question": "q"}).json()[
        "low_confidence"] is True


def test_low_confidence_does_not_change_gap_judgement(monkeypatch):
    """置信度只告警，不参与缺口判定（相似度区分不开缺口，见 Day 5/7）"""
    monkeypatch.setattr(qa_api, "get_engine", lambda: FakeEngine(10))
    body = client.post("/api/ask", json={"kb_id": "k", "question": "q"}).json()
    assert body["low_confidence"] is True
    assert body["is_gap"] is False and body["answer_status"] == "full"
