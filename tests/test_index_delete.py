"""Day 36：`VectorStore.delete_chunks`（删文档时用）。

为什么单独测：删除是唯一会**丢数据**的操作，而且顺序错了会留下「SQLite 里没有、
Chroma 里还在」的孤儿向量——那种状态只能重建才能修。这里守三件事：
1. 真的删掉了（集合条数减少）；
2. 幂等（重复删不报错）；
3. 只删指定的那些 id，别误伤同库其它 chunk。
"""

import hashlib
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.enums import ChunkStatus, DocumentStatus
from app.db.models import Base, Chunk, Document, KnowledgeBase
from app.index import vector_store as vs_module


class FakeEmbeddings:
    DIM = 32

    def _vec(self, text):
        vec = [0.0] * self.DIM
        for ch in text:
            vec[int(hashlib.md5(ch.encode()).hexdigest(), 16) % self.DIM] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(vs_module, "get_embeddings", lambda: FakeEmbeddings())
    engine = create_engine(f"sqlite:///{tmp_path / 'del.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(vs_module, "SessionLocal", factory)
    s = vs_module.VectorStore(path=str(tmp_path / "chroma"))
    s.session_factory = factory
    return s, factory


def seed(factory):
    db = factory()
    try:
        kb_id, doc_id = str(uuid.uuid4()), str(uuid.uuid4())
        db.add(KnowledgeBase(id=kb_id, name="库"))
        db.add(Document(id=doc_id, kb_id=kb_id, name="a.md", file_type="md",
                        status=DocumentStatus.READY.value))
        for i, text in enumerate(["住宿 500", "餐饮 100", "高铁二等座"]):
            db.add(Chunk(id=f"c{i}", document_id=doc_id, content=text,
                         content_hash=hashlib.sha256(text.encode()).hexdigest(),
                         header_path="h", sequence=i, status=ChunkStatus.ACTIVE.value))
        db.commit()
        return kb_id, doc_id
    finally:
        db.close()


def test_delete_chunks_removes_only_listed(store):
    s, factory = store
    kb_id, doc_id = seed(factory)
    assert s.add_document_chunks(kb_id, doc_id) == 3
    assert s.collection_count(kb_id) == 3

    assert s.delete_chunks(kb_id, ["c0", "c1"]) == 2
    assert s.collection_count(kb_id) == 1


def test_delete_chunks_is_idempotent(store):
    s, factory = store
    kb_id, doc_id = seed(factory)
    s.add_document_chunks(kb_id, doc_id)

    assert s.delete_chunks(kb_id, ["c0"]) == 1
    assert s.delete_chunks(kb_id, ["c0"]) == 1   # 再删一次不报错
    assert s.delete_chunks(kb_id, []) == 0       # 空列表直接返回，不碰 Chroma
    assert s.collection_count(kb_id) == 2
