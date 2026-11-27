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
from app.db.models import Base, Chunk, Document, Experience, KnowledgeBase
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


def test_rebuild_restores_experiences(store):
    """Day 30：重建文档集合后，verified 经验必须从 SQLite 重灌回来。

    锁的是 `drop_collections()` 把经验一起删掉之后的补救；
    删掉 `_rebuild_experiences` 调用这条会红。
    """
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    db = store.session_factory()
    db.add(Experience(id="exp-1", kb_id=kb_id, title="住宿", content="一线城市 600 元/晚",
                      status="verified", needs_review=1, verified_by="alice",
                      verified_at="2026-11-25T00:00:00+00:00"))
    db.commit()
    db.close()
    store.upsert_experiences(kb_id, [{
        "id": "exp-1",
        "content": "住宿 一线城市 600 元/晚",
        "metadata": {"type": "experience", "experience_id": "exp-1",
                     "needs_review": True, "verified_by": "alice",
                     "verified_at": "2026-11-25T00:00:00+00:00"},
    }])

    assert store.collection_count(kb_id, "experiences") == 1
    store.rebuild_index(kb_id)

    assert store.collection_count(kb_id, "experiences") == 1        # 没被清掉
    hits = store.search_experiences(kb_id, "住宿标准", top_k=3)
    assert hits and hits[0]["id"] == "exp-1"
    assert hits[0]["metadata"]["needs_review"] is True              # metadata 也回来了


def test_rebuild_can_skip_experiences(store):
    """`include_experiences=False` 时只重建文档集合（Day 31 搭实验库可能要用）。"""
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)
    store.upsert_experiences(kb_id, [{
        "id": "exp-1", "content": "住宿", "metadata": {"experience_id": "exp-1"},
    }])

    store.rebuild_index(kb_id, include_experiences=False)

    assert store.collection_count(kb_id, "experiences") == 0
    assert store.collection_count(kb_id) == 4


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


# ---------- 双集合检索：加权合并（Day 27）----------


def _hit(hit_id, similarity, source, needs_review=False):
    metadata = {"needs_review": needs_review} if source == "experience" else {}
    return {
        "id": hit_id,
        "content": f"内容{hit_id}",
        "distance": None if similarity is None else 1 - similarity,
        "similarity": similarity,
        "metadata": metadata,
        "source": source,
        "header_path": "",
    }


def test_merge_boosts_similar_experience_but_not_unrelated_one(store):
    """经验 ×1.2 才能压过相似度更高的文档；无关经验依然排在后面。

    锁的是「经验一律排最前」（会把回答带偏）与「忘了乘权重」（等于没提优先级）两种写法。
    """
    doc_hits = [_hit("d1", 0.90, "document"), _hit("d_bm25", None, "document")]
    exp_hits = [_hit("x_hit", 0.80, "experience"), _hit("x_weak", 0.20, "experience")]

    merged = store._merge_with_experiences(doc_hits, exp_hits, top_k=4)

    assert [h["id"] for h in merged] == ["x_hit", "d1", "d_bm25", "x_weak"]
    assert merged[0]["merge_score"] == pytest.approx(0.96)      # 0.80 × 1.2
    assert merged[-1]["merge_score"] == pytest.approx(0.24)     # 0.20 × 1.2


def test_bm25_only_hit_is_not_buried_by_experiences(store):
    """BM25-only 命中没有余弦分，不能被当成 0 沉到底（Day 10 缺陷 A 的回归锁）。

    等效相似度取本次文档召回的最高值 → 它至少与最相关的文档同级，
    彼此之间保持原 RRF 顺序（稳定排序）。
    """
    doc_hits = [_hit("d_vec", 0.72, "document"), _hit("d_lex", None, "document")]
    exp_hits = [_hit("x_weak", 0.40, "experience")]        # 0.48，低于 0.72

    merged = store._merge_with_experiences(doc_hits, exp_hits, top_k=3)

    assert [h["id"] for h in merged] == ["d_vec", "d_lex", "x_weak"]
    assert merged[1]["merge_score"] == pytest.approx(0.72)   # 等同于最高文档分，不是 0


def test_needs_review_experience_is_penalized(store):
    """待复核经验 ×0.8：相同相似度下要排到文档后面（不能压着文档给出包答案）。"""
    doc_hits = [_hit("d1", 0.90, "document")]
    exp_hits = [
        _hit("x_ok", 0.80, "experience", needs_review=False),
        _hit("x_review", 0.80, "experience", needs_review=True),
    ]

    merged = store._merge_with_experiences(doc_hits, exp_hits, top_k=3)

    assert [h["id"] for h in merged] == ["x_ok", "d1", "x_review"]
    assert merged[0]["merge_score"] == pytest.approx(0.96)   # 0.80 × 1.2
    assert merged[-1]["merge_score"] == pytest.approx(0.768)  # 0.80 × 1.2 × 0.8


def test_pending_review_chunk_is_not_retrieved(store):
    """Day 29：标了 pending_review 的旧 chunk 必须退出检索。

    锁两件事：
    1. `where={"status":"active"}` 真的生效；
    2. 打标时必须同步 Chroma metadata（只改 SQLite 的话过滤读不到，这条也会红）。
    """
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    query = "一线城市员工级住宿标准 500 元 超标审批"
    assert any("住宿" in h["content"] for h in store.search(kb_id, query, top_k=5))

    db = store.session_factory()
    target = (
        db.query(Chunk)
        .filter(Chunk.document_id == doc_id, Chunk.content.like("%住宿%"))
        .first()
    )
    target_id = target.id
    target.status = ChunkStatus.PENDING_REVIEW.value      # ① SQLite
    db.commit()
    db.close()
    store.update_chunk_status(                            # ② Chroma metadata
        kb_id, [target_id], ChunkStatus.PENDING_REVIEW.value
    )

    hits = store.search(kb_id, query, top_k=5)
    assert hits, "其他 chunk 仍应可检索"
    assert all(h["id"] != target_id for h in hits)

    check = store.consistency_check(kb_id, verbose=False)
    assert check["ok"] is True          # 比的是 active 数，不是总条数
    assert check["chroma_stale"] >= 1   # 旧向量故意留着


def test_db_only_status_change_does_not_affect_retrieval(store):
    """说明性用例：只改 SQLite、不同步 metadata 时检索**仍会**命中。

    这正是 `update_chunk_status()` 不能省的原因 —— 它防的是
    「以为标完了、其实检索读的是另一份数据」这类假成功。
    """
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)

    db = store.session_factory()
    target = (
        db.query(Chunk)
        .filter(Chunk.document_id == doc_id, Chunk.content.like("%住宿%"))
        .first()
    )
    target_id = target.id
    target.status = ChunkStatus.PENDING_REVIEW.value
    db.commit()
    db.close()

    hits = store.search(kb_id, "一线城市员工级住宿标准 500 元 超标审批", top_k=5)
    assert any(h["id"] == target_id for h in hits)      # 没同步 metadata → 仍被检索到


def test_search_includes_experiences_by_default(store):
    """Day 27：不显式传 include_experiences 时，默认就要查经验集合（走 config）。"""
    kb_id, doc_id = make_kb(store.session_factory)
    store.add_document_chunks(kb_id, doc_id)
    store.upsert_experiences(kb_id, [{
        "id": "exp-1",
        "content": "一线城市员工级住宿标准为 600 元每晚（已审核的经验修订）",
        "metadata": {
            "type": "experience", "experience_id": "exp-1", "needs_review": False,
            "verified_by": "alice", "verified_at": "2026-11-25T00:00:00+00:00",
        },
    }])

    hits = store.search(kb_id, "一线城市员工级住宿标准是多少", top_k=5)
    assert any(h["source"] == "experience" for h in hits)
    # merge_score 是排障用的（为什么这条经验排在第三），别以后被人删了
    assert all("merge_score" in h for h in hits)

    off = store.search(
        kb_id, "一线城市员工级住宿标准是多少", top_k=5, include_experiences=False
    )
    assert all(h["source"] == "document" for h in off)
