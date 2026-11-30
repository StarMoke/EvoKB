"""Day 36：文档列表与删除接口。

守三件事：
1. 列表带 chunk 状态统计、按 doc_key/version 排序；库不存在 → 404（不是空列表）；
2. 删除**先删向量再删库**（向量可重建，孤儿向量不行）；
3. 删除后 `related_chunks` 引用过这些片段的**已验证经验**被置 `needs_review`（知识不删）。

用临时库 + 假向量库，不碰真实 Chroma / 真实数据。
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import kb as kb_module
from app.db.models import Base, Chunk, Document, Experience, KnowledgeBase
from app.main import app

client = TestClient(app)


class FakeStore:
    """记录 delete_chunks / upsert_experiences 的调用。"""

    def __init__(self):
        self.deleted = []
        self.upserted = []

    def delete_chunks(self, kb_id, ids):
        self.deleted.append((kb_id, list(ids)))
        return len(ids)

    def upsert_experiences(self, kb_id, items):
        self.upserted.append((kb_id, [i["id"] for i in items]))
        return [i["id"] for i in items]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'docs.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(kb_module, "SessionLocal", factory)
    store = FakeStore()
    monkeypatch.setattr(kb_module, "get_vector_store", lambda: store)
    return factory, store


def _seed(factory, kb_id="kb1"):
    db = factory()
    try:
        db.add(KnowledgeBase(id=kb_id, name="测试库"))
        doc_v1 = Document(id="doc-v1", kb_id=kb_id, name="制度v1.md", doc_key="HR-001",
                          version=1, file_type="md", status="ready")
        doc_v2 = Document(id="doc-v2", kb_id=kb_id, name="制度v2.md", doc_key="HR-001",
                          version=2, file_type="md", status="ready")
        db.add_all([doc_v1, doc_v2])
        db.add_all([
            Chunk(id="c1", document_id="doc-v1", content="甲", content_hash="h1",
                  header_path="A", sequence=0, status="active"),
            Chunk(id="c2", document_id="doc-v1", content="乙", content_hash="h2",
                  header_path="B", sequence=1, status="pending_review"),
            Chunk(id="c3", document_id="doc-v2", content="丙", content_hash="h3",
                  header_path="A", sequence=0, status="active"),
        ])
        # 一条已验证经验，依据片段包含 c1（删 doc-v1 后应被标待复核）
        db.add(Experience(
            id="exp1", kb_id=kb_id, title="经验", content="内容", source="correction",
            status="verified", related_chunks=json.dumps(["c1", "zzz"]), needs_review=0,
        ))
        # 一条候选，不该被动到
        db.add(Experience(
            id="exp2", kb_id=kb_id, title="候选", content="内容", source="correction",
            status="candidate", related_chunks=json.dumps(["c1"]), needs_review=0,
        ))
        db.commit()
    finally:
        db.close()


def test_list_documents_counts_and_order(env):
    factory, _ = env
    _seed(factory)

    body = client.get("/api/kb/kb1/documents").json()

    assert [d["document_id"] for d in body] == ["doc-v1", "doc-v2"]  # doc_key, version
    first = body[0]
    assert first["chunks"] == 2
    assert first["chunks_active"] == 1
    assert first["chunks_pending_review"] == 1
    assert first["version"] == 1
    assert body[1]["chunks"] == 1


def test_list_documents_unknown_kb_is_404(env):
    resp = client.get("/api/kb/nope/documents")
    assert resp.status_code == 404


def test_delete_document_removes_rows_vectors_and_flags_experience(env):
    factory, store = env
    _seed(factory)

    resp = client.delete("/api/documents/doc-v1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["chunks_deleted"] == 2
    assert body["experiences_flagged"] == ["exp1"]

    # 1) 向量先删、且删的是这份文档的两个 chunk
    assert store.deleted == [("kb1", ["c1", "c2"])]
    # 2) 行没了（chunk 级联），另一份文档不受影响
    db = factory()
    try:
        assert db.query(Document).filter(Document.id == "doc-v1").count() == 0
        assert db.query(Chunk).filter(Chunk.document_id == "doc-v1").count() == 0
        assert db.query(Chunk).filter(Chunk.document_id == "doc-v2").count() == 1
        # 3) 已验证经验被标待复核，且 metadata 同步；候选不动
        exp1 = db.query(Experience).filter(Experience.id == "exp1").one()
        exp2 = db.query(Experience).filter(Experience.id == "exp2").one()
        assert exp1.needs_review == 1
        assert exp2.needs_review == 0
    finally:
        db.close()
    assert store.upserted and store.upserted[0][1] == ["exp1"]


def test_delete_document_twice_is_404(env):
    factory, _ = env
    _seed(factory)
    assert client.delete("/api/documents/doc-v1").status_code == 200
    assert client.delete("/api/documents/doc-v1").status_code == 404


def test_delete_keeps_experience_status(env):
    """标记的是 `needs_review`，不是把经验改成 deprecated/删掉——知识本身不删。"""
    factory, _ = env
    _seed(factory)
    client.delete("/api/documents/doc-v1")
    db = factory()
    try:
        assert db.query(Experience).filter(Experience.id == "exp1").one().status == "verified"
    finally:
        db.close()


def test_delete_document_without_chunks_skips_flags(env):
    factory, store = env
    db = factory()
    try:
        db.add(KnowledgeBase(id="kb2", name="空库"))
        db.add(Document(id="doc-empty", kb_id="kb2", name="空.md", doc_key="E-1",
                        version=1, file_type="md", status="ready"))
        db.commit()
    finally:
        db.close()

    body = client.delete("/api/documents/doc-empty").json()
    assert body["chunks_deleted"] == 0
    assert body["experiences_flagged"] == []
    assert store.deleted == []  # 没有 chunk 就不该调 Chroma
