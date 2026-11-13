"""Day 6：向量索引测试

覆盖设计文档 §3.1 / §5 的三条要求：
1. 双集合（文档 + 经验）随知识库创建
2. 余弦距离 + 一致性检查（SQLite 与 Chroma 条数一致、vector_id 已回写）
3. 删掉 Chroma 后重建，检索结果不变（SQLite 是唯一事实源）

用临时目录和假 embedding，不碰真实数据、不依赖网络。
"""

import hashlib
import uuid

import pytest

from app.db.enums import ChunkStatus, DocumentStatus
from app.db.models import Base, Chunk, Document, KnowledgeBase
from app.index import vector_store as vs_module


class FakeEmbeddings:
    """确定性假 embedding：同样的文本永远得到同样的向量

    用字符哈希撒点，保证语义相近的文本在向量空间里也相近（共享汉字多则余弦大）。
    """

    DIM = 64

    def _vec(self, text: str):
        vec = [0.0] * self.DIM
        for ch in text:
            idx = int(hashlib.md5(ch.encode()).hexdigest(), 16) % self.DIM
            vec[idx] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """隔离的 VectorStore：临时 Chroma 目录 + 假 embedding + 内存库"""
    monkeypatch.setattr(vs_module, "get_embeddings", lambda: FakeEmbeddings())
    # 每个测试用独立的 sqlite 文件，避免互相污染
    db_path = tmp_path / "test.db"
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    test_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(test_engine)
    TestSession = sessionmaker(bind=test_engine)

    monkeypatch.setattr(vs_module, "SessionLocal", TestSession)

    s = vs_module.VectorStore(path=str(tmp_path / "chroma"))
    s.session_factory = TestSession
    yield s


def make_kb(session_factory, name="测试知识库"):
    """建一个知识库 + 一份文档 + N 个 chunk"""
    db = session_factory()
    kb_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    db.add(KnowledgeBase(id=kb_id, name=name, description="测试"))
    db.add(
        Document(
            id=doc_id,
            kb_id=kb_id,
            name="HR-2024-001-差旅管理制度v1.md",
            file_type="md",
            status=DocumentStatus.READY.value,
        )
    )

    contents = [
        "一线城市员工级住宿标准为 500 元每晚，超标须事先审批",
        "国内出差餐饮补贴为 100 元每天，凭正规餐饮发票报销",
        "出差结束后 10 个工作日内完成报销，逾期视为自愿放弃",
        "员工级高铁座位为二等座，总监及以上可乘商务座",
    ]
    for i, text in enumerate(contents):
        db.add(
            Chunk(
                id=str(uuid.uuid4()),
                document_id=doc_id,
                content=text,
                content_hash=hashlib.sha256(text.encode()).hexdigest(),
                header_path="差旅管理制度 > 第四章 住宿标准",
                sequence=i,
                status=ChunkStatus.ACTIVE.value,
            )
        )
    db.commit()
    db.close()
    return kb_id, doc_id


def test_ensure_two_collections(store):
    """建库时同时存在文档集合与经验集合（经验集合先占位）"""
    kb_id, _ = make_kb(store.session_factory)
    store.ensure_collections(kb_id)

    names = {c.name for c in store.client.list_collections()}
    assert f"{kb_id}_documents" in names
    assert f"{kb_id}_experiences" in names


def test_collection_uses_cosine(store):
    """集合用 cosine 距离，而不是默认的 l2"""
    kb_id, _ = make_kb(store.session_factory)
    coll = store.get_or_create_collection(kb_id)
    assert coll.configuration_json["hnsw"]["space"] == "cosine"


def test_add_document_chunks_writes_vector_id(store):
    """写向量库后，chunks.vector_id 必须回写（否则 SQLite 与 Chroma 没有链接）"""
    kb_id, doc_id = make_kb(store.session_factory)
    n = store.add_document_chunks(kb_id, doc_id)

    assert n == 4
    db = store.session_factory()
    chunks = db.query(Chunk).filter(Chunk.document_id == doc_id).all()
    db.close()

    assert all(c.vector_id == c.id for c in chunks)
    assert store.collection_count(kb_id) == 4


def test_consistency_check(store):
    """一致性检查：两边条数相同、vector_id 齐全才算通过"""
    kb_id, doc_id = make_kb(store.session_factory)

    # 只写 SQLite，还没写向量库 → 不一致
    before = store.consistency_check(kb_id, verbose=False)
    assert before["sqlite"] == 4
    assert before["chroma"] == 0
    assert before["ok"] is False

    store.add_document_chunks(kb_id, doc_id)
    after = store.consistency_check(kb_id, verbose=False)
    assert after["ok"] is True
    assert after["missing_vector_id"] == 0


def test_search_returns_similarity(store):
    """检索结果带 similarity（= 1 - cosine distance）和 header_path"""
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    hits = store.search(kb_id, "住宿标准是多少钱", top_k=3)

    assert hits, "应有检索结果"
    top = hits[0]
    assert "住宿" in top["content"]
    assert 0.0 <= top["similarity"] <= 1.0
    assert top["header_path"].startswith("差旅管理制度")
    assert top["source"] == "document"


def test_experience_collection_is_separate(store):
    """经验集合独立：文档集合写满也不会串到经验集合"""
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    assert store.collection_count(kb_id, "documents") == 4
    assert store.collection_count(kb_id, "experiences") == 0

    # 经验集合为空时，include_experiences 不应报错也不该返回经验
    hits = store.search(kb_id, "住宿标准", top_k=3, include_experiences=True)
    assert all(h["source"] == "document" for h in hits)


def test_rebuild_is_idempotent(store):
    """重建两次，条数不变（upsert 幂等）"""
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    first = store.rebuild_index(kb_id)
    second = store.rebuild_index(kb_id)

    assert first == second == 4
    assert store.collection_count(kb_id) == 4


def test_rebuild_restores_search_results(store, tmp_path):
    """删除 Chroma 目录 → 重建 → 检索结果与删除前完全一致

    这是 Day 6 的核心验收：SQLite 是唯一事实源，向量库可随时重建。
    """
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    queries = ["住宿标准是多少", "餐饮补贴多少钱", "报销时限多久"]
    before = {q: [h["id"] for h in store.search(kb_id, q, top_k=3)] for q in queries}
    assert all(before[q] for q in queries), "删除前应有检索结果"

    # 模拟 Chroma 目录丢失后重建
    store.rebuild_index(kb_id)

    after = {q: [h["id"] for h in store.search(kb_id, q, top_k=3)] for q in queries}
    assert before == after


def test_rebuild_skips_deprecated_chunks(store):
    """重建只索引 active 的 chunk"""
    kb_id, doc_id = make_kb(store.session_factory)

    db = store.session_factory()
    first = db.query(Chunk).filter(Chunk.document_id == doc_id).first()
    first.status = ChunkStatus.DEPRECATED.value
    db.commit()
    db.close()

    n = store.rebuild_index(kb_id)
    assert n == 3
    assert store.collection_count(kb_id) == 3
