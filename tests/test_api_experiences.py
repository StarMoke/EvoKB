"""Day 17：`POST /api/experiences`（管理员补充候选）的接口层用例。

真实 FastAPI + TestClient？是；但库是临时的、LLM 被换成「一调就炸」的替身，不联网。

覆盖：
- 成功创建（字段去空白、scope 传入、submitted_by 写进 evidence）
- 参数校验 400（空标题 / 空内容）
- 知识库不存在 404
- **manual 路径不调用 LLM 提取**（autouse 夹具把提取函数换成抛断言）
- 不写 status_changes（Day 16 约定：创建不是迁移）
- scope 默认「全员」
- 已知限制：管理员连续提交两条相同内容会各存一条（无去重，记在 devlog）
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import correct as correct_module
from app.api import experiences as experiences_module
from app.db.models import Base, Experience, KnowledgeBase, StatusChange
from app.graphs import candidate_graph
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'api_exp.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(correct_module, "SessionLocal", factory)
    monkeypatch.setattr(experiences_module, "SessionLocal", factory)
    session = factory()
    try:
        session.add(KnowledgeBase(id="kb1", name="测试库"))
        session.commit()
    finally:
        session.close()
    return factory


@pytest.fixture(autouse=True)
def no_llm_extract(monkeypatch):
    """manual 不该走 LLM 提取；一旦走了就让用例炸掉，而不是静默联网。"""

    def boom(*args, **kwargs):
        raise AssertionError("manual 路径不应调用 LLM 提取")

    monkeypatch.setattr(candidate_graph, "extract_with_llm", boom)


def post(payload):
    return client.post("/api/experiences", json=payload)


def all_experiences(db):
    session = db()
    try:
        return session.query(Experience).all()
    finally:
        session.close()


def test_create_manual_candidate(db):
    resp = post({
        "kb_id": "kb1",
        "title": "  一线城市住宿标准  ",
        "content": " 500 元/晚 ",
        "scope": "一线城市员工级",
        "submitted_by": "alice",
    })

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "candidate"
    assert body["created"] is True
    assert body["title"] == "一线城市住宿标准"        # 去首尾空白
    assert body["content"] == "500 元/晚"
    assert body["gap_id"] is None                     # manual 没有对应缺口
    assert body["extract_version"] == ""              # 没过 LLM，没有版本号

    saved = all_experiences(db)
    assert len(saved) == 1
    assert saved[0].source == "manual"
    assert saved[0].scope == "一线城市员工级"
    assert saved[0].qa_record_id is None

    evidence = json.loads(saved[0].evidence)
    assert evidence["submitted_by"] == "alice"
    assert evidence["extract_version"] is None
    assert evidence["quotes"] == []


def test_scope_defaults_to_all_staff(db):
    resp = post({"kb_id": "kb1", "title": "t", "content": "c"})
    assert resp.status_code == 200
    assert all_experiences(db)[0].scope == "全员"


def test_submitted_by_defaults_to_admin(db):
    post({"kb_id": "kb1", "title": "t", "content": "c"})
    evidence = json.loads(all_experiences(db)[0].evidence)
    assert evidence["submitted_by"] == "admin"


@pytest.mark.parametrize(("payload", "detail"), [
    ({"kb_id": "kb1", "title": "   ", "content": "c"}, "标题"),
    ({"kb_id": "kb1", "title": "t", "content": "   "}, "内容"),
])
def test_blank_fields_return_400(db, payload, detail):
    resp = post(payload)
    assert resp.status_code == 400
    assert detail in resp.json()["detail"]
    assert all_experiences(db) == []


def test_unknown_kb_returns_404(db):
    resp = post({"kb_id": "no-such", "title": "t", "content": "c"})
    assert resp.status_code == 404
    assert all_experiences(db) == []


def test_create_does_not_write_status_changes(db):
    """Day 18 的验收是「5 通过 + 3 驳回 = 8 条日志」，创建写日志会让这个数对不上。"""
    post({"kb_id": "kb1", "title": "t", "content": "c"})
    session = db()
    try:
        assert session.query(StatusChange).count() == 0
    finally:
        session.close()


def test_same_content_twice_creates_two_rows(db):
    """已知限制（已记 devlog）：manual 没有去重，部分唯一索引只覆盖 correction。

    这条把当前行为钉住；若以后加去重，这条会红，提醒同步改 Day 18 审核台的预期。
    """
    first = post({"kb_id": "kb1", "title": "t", "content": "同一内容"})
    second = post({"kb_id": "kb1", "title": "t", "content": "同一内容"})

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["experience_id"] != second.json()["experience_id"]
    assert len(all_experiences(db)) == 2
