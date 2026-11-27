"""Day 26：`GET /api/injection-tasks`（回灌任务状态查询）的用例。

这个接口的价值在排障：经验「通过了却在检索里没有」时，先看任务是
pending / running / failed，而不是去翻 Chroma。
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import injection as injection_module
from app.db.models import Base, Experience, InjectionTask, KnowledgeBase
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(injection_module, "SessionLocal", factory)
    session = factory()
    try:
        session.add(KnowledgeBase(id="kb1", name="测试库"))
        session.add(Experience(id="e1", kb_id="kb1", title="一线城市住宿", content="500 元/晚",
                               status="verified"))
        session.add(Experience(id="e2", kb_id="kb1", title="远程补贴", content="30 元/天",
                               status="candidate"))
        session.commit()
    finally:
        session.close()
    return factory


def add_task(db, task_id, exp_id, key, status="pending", retry=0):
    session = db()
    try:
        session.add(InjectionTask(id=task_id, experience_id=exp_id, injection_key=key,
                                  status=status, retry_count=retry))
        session.commit()
    finally:
        session.close()


def fetch(**params):
    return client.get("/api/injection-tasks", params=params)


def test_empty_list(db):
    body = fetch().json()
    assert body == {"items": [], "total": 0}


def test_list_includes_title_and_experience_status(db):
    add_task(db, "t1", "e1", "e1:1", status="failed", retry=3)

    item = fetch().json()["items"][0]
    assert item["injection_key"] == "e1:1"
    assert item["status"] == "failed"
    assert item["retry_count"] == 3
    assert item["title"] == "一线城市住宿"          # 便于直接看出是哪条知识
    assert item["experience_status"] == "verified"


def test_filter_by_status(db):
    add_task(db, "t1", "e1", "e1:1", status="pending")
    add_task(db, "t2", "e2", "e2:1", status="done")

    items = fetch(status="done").json()["items"]
    assert [i["task_id"] for i in items] == ["t2"]


def test_filter_by_kb(db):
    add_task(db, "t1", "e1", "e1:1")

    assert fetch(kb_id="kb1").json()["total"] == 1
    assert fetch(kb_id="other").json()["total"] == 0


def test_unknown_status_is_400(db):
    assert fetch(status="nonsense").status_code == 400


def test_limit_bounds(db):
    assert fetch(limit=0).status_code == 400
    assert fetch(limit=500).status_code == 400


def test_run_pending_tasks_calls_worker(db, monkeypatch):
    """Day 30：在本进程里跑回灌（解决 Chroma 跨进程不可见，演示用）。"""
    from app.injection import worker

    seen = {}

    def fake_process(session_factory=None):
        seen["factory"] = session_factory
        return {"done": 1, "skipped": 0, "retry": 0, "failed": 0}

    monkeypatch.setattr(worker, "process_pending_tasks", fake_process)

    body = client.post("/api/injection-tasks/run").json()

    assert body["stats"]["done"] == 1
    assert seen["factory"] is not None      # 传了 session_factory（否则会用默认的）
