"""Day 18：`GET /api/experiences`（候选列表）的用例。

重点：排序必须稳定且符合业务优先级、block 默认隐藏、confidence 为 NULL 时排在最后、
total 是「过滤之后」的数量（否则前端看到的总数和实际显示条数对不上）。
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import experiences as experiences_module
from app.db.models import Base, Experience, KnowledgeBase, QARecord
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'list.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(experiences_module, "SessionLocal", factory)
    session = factory()
    try:
        session.add(KnowledgeBase(id="kb1", name="测试库"))
        session.commit()
    finally:
        session.close()
    return factory


def add(db, exp_id, *, pre_review_status="pass", confidence=None, kb_id="kb1",
        status="candidate", created_at="2026-11-18T10:00:00", qa_record_id=None,
        evidence=None, evidence_raw=None):
    session = db()
    try:
        row = Experience(
            id=exp_id, kb_id=kb_id, title=f"标题-{exp_id}", content="内容",
            source="manual", status=status, scope="全员",
            pre_review_status=pre_review_status, confidence=confidence,
            created_at=created_at, qa_record_id=qa_record_id,
            evidence=evidence_raw if evidence_raw is not None
            else json.dumps(evidence or {"user_input": "原文", "submitted_by": "alice"}),
            related_chunks="[]",
        )
        session.add(row)
        session.commit()
    finally:
        session.close()


def fetch(db, **params):
    payload = {"kb_id": "kb1", **params}
    return client.get("/api/experiences", params=payload)


# ---------- 参数校验 ----------


def test_unknown_status_returns_400(db):
    resp = fetch(db, status="canidate")      # 拼错
    assert resp.status_code == 400
    assert "未知的经验状态" in resp.json()["detail"]


def test_kb_id_is_required(db):
    """kb_id 必填，和 GET /api/gaps 保持一致；不传应被 FastAPI 拦成 422。"""
    assert client.get("/api/experiences").status_code == 422


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 500}, {"offset": -1}])
def test_pagination_bounds(db, params):
    assert fetch(db, **params).status_code == 400


# ---------- 排序 ----------


def test_sort_order_is_unfinished_flag_pass_block(db):
    """Day 25：预审未完成（NULL）排最前，它比 flag 更需要人看。"""
    add(db, "e_pass", pre_review_status="pass")
    add(db, "e_flag", pre_review_status="flag")
    add(db, "e_block", pre_review_status="block")
    add(db, "e_null", pre_review_status=None)

    ids = [i["experience_id"] for i in fetch(db, include_blocked=True).json()["items"]]
    assert ids == ["e_null", "e_flag", "e_pass", "e_block"]


def test_unknown_enum_value_sorts_last(db):
    """将来新增枚举值时，不认识的排最后，不抢已有优先级。"""
    add(db, "e_future", pre_review_status="deferred")
    add(db, "e_pass", pre_review_status="pass")

    ids = [i["experience_id"] for i in fetch(db).json()["items"]]
    assert ids == ["e_pass", "e_future"]


def test_failed_pre_review_is_visible_by_default(db):
    """预审未完成不是「拦下了」：不得被 include_blocked 的过滤连带隐藏。"""
    add(db, "e_null", pre_review_status=None)
    add(db, "e_block", pre_review_status="block")

    body = fetch(db).json()
    assert [i["experience_id"] for i in body["items"]] == ["e_null"]
    assert body["total"] == 1


def test_block_is_hidden_by_default_but_total_matches_filtered_count(db):
    add(db, "e_pass", pre_review_status="pass")
    add(db, "e_block", pre_review_status="block")

    body = fetch(db).json()
    assert [i["experience_id"] for i in body["items"]] == ["e_pass"]
    assert body["total"] == 1          # 过滤之后的数量，不是 2

    body = fetch(db, include_blocked=True).json()
    assert body["total"] == 2
    assert len(body["items"]) == 2


def test_confidence_desc_with_null_last(db):
    """None 不能参与比大小；NULL 必须排在同一优先级的最后。"""
    add(db, "e_null", confidence=None)
    add(db, "e_low", confidence=0.3)
    add(db, "e_high", confidence=0.9)

    ids = [i["experience_id"] for i in fetch(db).json()["items"]]
    assert ids == ["e_high", "e_low", "e_null"]


def test_sorting_is_stable_for_identical_scores(db):
    """同分时按 created_at → id 兜底，否则页面每次刷新顺序都会跳。"""
    add(db, "b", confidence=0.5, created_at="2026-11-18T10:00:00")
    add(db, "a", confidence=0.5, created_at="2026-11-18T10:00:00")
    add(db, "c", confidence=0.5, created_at="2026-11-18T09:00:00")

    ids = [i["experience_id"] for i in fetch(db).json()["items"]]
    assert ids == ["c", "a", "b"]       # 更早的在前；同时间按 id


# ---------- 分页 ----------


def test_pagination_slices_after_sorting(db):
    add(db, "e1", confidence=0.9)
    add(db, "e2", confidence=0.5)
    add(db, "e3", confidence=0.1)

    first = fetch(db, limit=2, offset=0).json()
    assert [i["experience_id"] for i in first["items"]] == ["e1", "e2"]
    assert first["total"] == 3

    second = fetch(db, limit=2, offset=2).json()
    assert [i["experience_id"] for i in second["items"]] == ["e3"]


# ---------- 字段内容 ----------


def test_only_requested_status_is_returned(db):
    add(db, "e_cand", status="candidate")
    add(db, "e_ver", status="verified")

    ids = [i["experience_id"] for i in fetch(db).json()["items"]]
    assert ids == ["e_cand"]

    ids = [i["experience_id"] for i in fetch(db, status="verified").json()["items"]]
    assert ids == ["e_ver"]


def test_other_kb_is_excluded(db):
    add(db, "e_mine", kb_id="kb1")
    add(db, "e_other", kb_id="kb2")
    ids = [i["experience_id"] for i in fetch(db).json()["items"]]
    assert ids == ["e_mine"]


def test_question_is_joined_from_qa_records(db):
    session = db()
    try:
        session.add(QARecord(id="r1", kb_id="kb1", question="住宿标准？", answer="不知道"))
        session.commit()
    finally:
        session.close()
    add(db, "e_with_qa", qa_record_id="r1")
    add(db, "e_manual", qa_record_id=None)

    items = {i["experience_id"]: i for i in fetch(db).json()["items"]}
    assert items["e_with_qa"]["question"] == "住宿标准？"
    assert items["e_manual"]["question"] == ""      # manual 路径没有原问题


def test_evidence_fields_are_flattened(db):
    add(db, "e1", evidence={"user_input": "用户原话", "submitted_by": "bob"})
    item = fetch(db).json()["items"][0]
    assert item["user_input"] == "用户原话"
    assert item["submitted_by"] == "bob"


def test_broken_evidence_does_not_break_list(db):
    """一条脏数据不能让整页打不开。"""
    add(db, "e_bad", evidence_raw="{not json")
    resp = fetch(db)
    assert resp.status_code == 200
    assert resp.json()["items"][0]["user_input"] == ""


def test_needs_review_is_boolean_in_response(db):
    session = db()
    try:
        session.add(Experience(id="e1", kb_id="kb1", title="t", content="c",
                               source="manual", status="candidate", needs_review=1,
                               evidence="{}", related_chunks="[]"))
        session.commit()
    finally:
        session.close()
    assert fetch(db).json()["items"][0]["needs_review"] is True
