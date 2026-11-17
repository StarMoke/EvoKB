"""Day 13 缺口接口（GET /api/gaps + resolve）的测试。

口径：
- count 现算（GROUP BY cluster_id），不读 count 列
- 代表问题 = 簇内 created_at 最小的那条
- reason 分布是字典，不取第一条
- 默认只出 open，status 参数可切 resolved
- 排序稳定：count DESC → created_at ASC → cluster_id ASC
- resolve 人工关闭整簇，resolved_by=manual

用临时库 + TestClient，不碰真实数据。
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import gaps as gaps_module
from app.db.models import Base, KnowledgeGap
from app.main import app

client = TestClient(app)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'gaps.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(gaps_module, "SessionLocal", factory)
    return factory


def _add_gap(factory, kb_id, question, cluster_id, reason="none", status="open",
             created_at="2026-11-16T10:00:00"):
    db = factory()
    try:
        gap = KnowledgeGap(
            id=str(uuid.uuid4()), kb_id=kb_id, question=question, cluster_id=cluster_id,
            reason=reason, status=status, count=1, created_at=created_at,
        )
        db.add(gap)
        db.commit()
    finally:
        db.close()


def _get(db, kb_id, **params):
    return client.get("/api/gaps", params={"kb_id": kb_id, **params}).json()


def test_count_is_aggregated_not_read_from_column(db):
    # 同簇两行，count 列都写 1（Day 11 遗留），接口必须 GROUP BY 算出 2
    _add_gap(db, "kb1", "年假几天？", "c1", created_at="2026-11-16T10:00:00")
    _add_gap(db, "kb1", "年假有几天", "c1", created_at="2026-11-16T10:01:00")

    body = _get(db, "kb1")
    assert body["total"] == 1
    assert body["items"][0]["count"] == 2


def test_reason_distribution_is_a_dict_not_first_row(db):
    _add_gap(db, "kb1", "年假几天？", "c1", reason="none", created_at="2026-11-16T10:00:00")
    _add_gap(db, "kb1", "年假有几天", "c1", reason="partial", created_at="2026-11-16T10:01:00")

    body = _get(db, "kb1")
    assert body["items"][0]["reason_distribution"] == {"none": 1, "partial": 1}


def test_representative_question_is_earliest(db):
    _add_gap(db, "kb1", "口语化的最新问法", "c1", created_at="2026-11-16T12:00:00")
    _add_gap(db, "kb1", "最早的规范问法", "c1", created_at="2026-11-16T10:00:00")

    body = _get(db, "kb1")
    assert body["items"][0]["representative_question"] == "最早的规范问法"


def test_default_returns_only_open(db):
    _add_gap(db, "kb1", "未解决", "c1", status="open", created_at="2026-11-16T10:00:00")
    _add_gap(db, "kb1", "已解决", "c2", status="resolved", created_at="2026-11-16T11:00:00")

    body = _get(db, "kb1")
    assert body["total"] == 1
    assert body["items"][0]["cluster_id"] == "c1"

    body = _get(db, "kb1", status="resolved")
    assert body["total"] == 1
    assert body["items"][0]["cluster_id"] == "c2"


def test_sorting_is_stable(db):
    # c1 count=3，c2 count=2，c3 count=2（c2 比 c3 早出现）
    for i in range(3):
        _add_gap(db, "kb1", f"c1 问法 {i}", "c1", created_at=f"2026-11-16T10:00:0{i}")
    _add_gap(db, "kb1", "c2 问法", "c2", created_at="2026-11-16T09:00:00")
    _add_gap(db, "kb1", "c2 另一问法", "c2", created_at="2026-11-16T09:01:00")
    _add_gap(db, "kb1", "c3 问法", "c3", created_at="2026-11-16T08:00:00")
    _add_gap(db, "kb1", "c3 另一问法", "c3", created_at="2026-11-16T08:01:00")

    body = _get(db, "kb1")
    # count 降序；c2/c3 同 count=2，c3 更早出现 → c3 在 c2 前
    assert [i["cluster_id"] for i in body["items"]] == ["c1", "c3", "c2"]


def test_pagination(db):
    for i in range(5):
        _add_gap(db, "kb1", f"问法 {i}", f"c{i}", created_at=f"2026-11-16T10:00:0{i}")

    body = _get(db, "kb1", limit=2, offset=0)
    assert body["total"] == 5
    assert len(body["items"]) == 2
    # 5 个簇 count 都=1，按 created_at 升序 → c0, c1
    assert [i["cluster_id"] for i in body["items"]] == ["c0", "c1"]

    body = _get(db, "kb1", limit=2, offset=4)
    assert len(body["items"]) == 1
    assert body["items"][0]["cluster_id"] == "c4"


def test_resolve_marks_whole_cluster_as_manual(db):
    _add_gap(db, "kb1", "问法一", "c1", created_at="2026-11-16T10:00:00")
    _add_gap(db, "kb1", "问法二", "c1", created_at="2026-11-16T10:01:00")
    _add_gap(db, "kb1", "别的簇", "c2", created_at="2026-11-16T10:02:00")

    resp = client.post("/api/gaps/c1/resolve")
    assert resp.status_code == 200
    assert resp.json() == {"cluster_id": "c1", "resolved": 2}

    # open 里只剩 c2；resolved 里有 c1（count=2）
    assert [i["cluster_id"] for i in _get(db, "kb1")["items"]] == ["c2"]
    resolved = _get(db, "kb1", status="resolved")
    assert resolved["items"][0]["cluster_id"] == "c1"
    assert resolved["items"][0]["count"] == 2


def test_resolve_nonexistent_cluster_returns_404(db):
    resp = client.post("/api/gaps/nope/resolve")
    assert resp.status_code == 404


def test_limit_out_of_range_returns_400(db):
    resp = client.get("/api/gaps", params={"kb_id": "kb1", "limit": 0})
    assert resp.status_code == 400
