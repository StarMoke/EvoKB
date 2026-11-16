"""向量存储管理：Chroma 双集合（文档 + 经验）"""

import threading
from functools import lru_cache
from typing import Dict, List, Optional

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import settings
from app.db.enums import ChunkStatus
from app.db.models import Chunk, Document
from app.db.session import SessionLocal
from app.index.lexical import BM25, rrf_fuse
from app.llm.client import get_embeddings

DOCUMENTS = "documents"
EXPERIENCES = "experiences"

# BM25 索引缓存：kb_id -> (签名, (BM25, {chunk_id: row}) | None)
_BM25_CACHE: Dict[str, tuple] = {}
_BM25_LOCK = threading.Lock()


def collection_name(kb_id: str, collection_type: str = DOCUMENTS) -> str:
    """集合命名：{kb_id}_{type}"""
    return f"{kb_id}_{collection_type}"


class VectorStore:
    """向量存储管理

    设计原则（设计文档 §3.1、§5）：
    - SQLite 是唯一事实源，Chroma 只是可重建的派生索引
    - 每个知识库两个集合：文档集合 + 经验集合（经验集合 Day 26 后才有内容）
    - 距离度量统一用 cosine
    """

    def __init__(self, path: Optional[str] = None):
        self.client = chromadb.PersistentClient(
            path=path or settings.chroma_path,
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self.embeddings = get_embeddings()

    # ---------- 集合管理 ----------

    def get_or_create_collection(self, kb_id: str, collection_type: str = DOCUMENTS):
        """获取或创建集合（余弦距离）"""
        return self.client.get_or_create_collection(
            name=collection_name(kb_id, collection_type),
            configuration={"hnsw": {"space": "cosine"}},
            metadata={"kb_id": kb_id, "type": collection_type},
        )

    def ensure_collections(self, kb_id: str):
        """确保文档集合与经验集合都存在（经验集合先占位，Day 26 前为空）"""
        self.get_or_create_collection(kb_id, DOCUMENTS)
        self.get_or_create_collection(kb_id, EXPERIENCES)

    def drop_collections(self, kb_id: str):
        """删除某知识库的两个集合"""
        for ctype in (DOCUMENTS, EXPERIENCES):
            try:
                self.client.delete_collection(name=collection_name(kb_id, ctype))
            except Exception:
                pass  # 集合不存在，忽略

    def collection_count(self, kb_id: str, collection_type: str = DOCUMENTS) -> int:
        return self.get_or_create_collection(kb_id, collection_type).count()

    # ---------- 写入 ----------

    def add_chunks(self, kb_id: str, chunks: List[Dict]) -> List[str]:
        """批量写入 chunk 到文档集合，返回写入的 vector id

        chunks: [{"id": "<chunk_id>", "content": "...", "metadata": {...}}, ...]
        """
        if not chunks:
            return []

        collection = self.get_or_create_collection(kb_id, DOCUMENTS)
        ids = [c["id"] for c in chunks]
        texts = [c["content"] for c in chunks]
        metadatas = [c.get("metadata", {}) for c in chunks]

        embeddings = self.embeddings.embed_documents(texts)
        collection.upsert(
            ids=ids,
            embeddings=embeddings,
            documents=texts,
            metadatas=metadatas,
        )
        return ids

    def add_document_chunks(self, kb_id: str, document_id: str) -> int:
        """把一份文档的全部活跃 chunk 写入向量库，并回写 chunks.vector_id

        返回写入条数。
        """
        db = SessionLocal()
        try:
            chunks = (
                db.query(Chunk)
                .filter(
                    Chunk.document_id == document_id,
                    Chunk.status == ChunkStatus.ACTIVE.value,
                )
                .order_by(Chunk.sequence)
                .all()
            )
            if not chunks:
                return 0

            payload = [
                {
                    "id": c.id,
                    "content": c.content,
                    "metadata": {
                        "document_id": c.document_id,
                        "header_path": c.header_path or "",
                        "status": c.status,
                        "sequence": c.sequence,
                    },
                }
                for c in chunks
            ]
            self.add_chunks(kb_id, payload)

            # 回写 vector_id（向量库里的 id 就是 chunk.id，一一对应）
            for c in chunks:
                c.vector_id = c.id
            db.commit()
            return len(chunks)
        finally:
            db.close()

    # ---------- 检索 ----------

    def search(
        self,
        kb_id: str,
        query: str,
        top_k: int = 5,
        include_experiences: bool = False,
        hybrid: Optional[bool] = None,
        expand_neighbors: Optional[bool] = None,
    ) -> List[Dict]:
        """检索文档集合（可选叠加经验集合）

        返回: [{"id", "content", "distance", "similarity", "metadata", "source",
                "header_path", "neighbors"}, ...]
        cosine 距离下 similarity = 1 - distance，范围 [-1, 1]，越接近 1 越相似。

        两处增强（Day 9 缺陷 A / B）：
        - hybrid：向量召回 + BM25 词面召回，用 RRF 融合。修「数字/表格类问题
          词面能匹配但语义不匹配」导致的漏召回。
        - expand_neighbors：给前几个命中补上同文档的相邻小节。修「关联条款被
          结构切分切开」——上限写在 §5.2、主条款在 §5.1 时，只取回一个就会
          答出「资料中没有关于上限的规定」。
        """
        hybrid = settings.retrieval_hybrid if hybrid is None else hybrid
        expand_neighbors = (
            settings.retrieval_expand_neighbors if expand_neighbors is None else expand_neighbors
        )

        query_embedding = self.embeddings.embed_query(query)
        candidate_k = max(top_k * 3, 10)

        doc_hits = self._query_collection(
            kb_id, DOCUMENTS, query_embedding, candidate_k, source="document"
        )

        if hybrid:
            doc_hits = self._fuse_with_lexical(kb_id, query, doc_hits, candidate_k)

        results = doc_hits[:top_k]

        if include_experiences:
            exp_collection = self.get_or_create_collection(kb_id, EXPERIENCES)
            if exp_collection.count() > 0:
                results = results + self._query_collection(
                    kb_id,
                    EXPERIENCES,
                    query_embedding,
                    max(1, top_k // 2),
                    source="experience",
                )

        if expand_neighbors:
            self._attach_neighbors(results, limit=settings.retrieval_expand_top)

        return results

    def _fuse_with_lexical(
        self, kb_id: str, query: str, vector_hits: List[Dict], candidate_k: int
    ) -> List[Dict]:
        """向量 + BM25 两路召回，RRF 融合。只对文档集合生效。"""
        bm25_hits = self._lexical_search(kb_id, query, candidate_k)
        if not bm25_hits:
            return vector_hits

        by_id = {h["id"]: h for h in vector_hits}
        for hit in bm25_hits:
            by_id.setdefault(hit["id"], hit)

        fused = rrf_fuse(
            [
                [h["id"] for h in vector_hits],
                [h["id"] for h in bm25_hits],
            ]
        )

        out: List[Dict] = []
        for doc_id, rrf_score in fused:
            hit = by_id.get(doc_id)
            if hit is None:
                continue
            hit["rrf_score"] = round(rrf_score, 6)
            out.append(hit)
        return out

    def _lexical_search(self, kb_id: str, query: str, top_k: int) -> List[Dict]:
        """BM25 词面召回（从 SQLite 建索引，不依赖 Chroma）"""
        index = self._bm25_index(kb_id)
        if index is None:
            return []

        bm25, rows = index
        out: List[Dict] = []
        for chunk_id, score in bm25.score(query)[:top_k]:
            row = rows.get(chunk_id)
            if not row:
                continue
            out.append(
                {
                    "id": chunk_id,
                    "content": row["content"],
                    "distance": None,
                    "similarity": None,  # 词面召回没有余弦相似度
                    "metadata": row["metadata"],
                    "header_path": row["metadata"].get("header_path", ""),
                    "source": "document",
                    "lexical_score": round(score, 4),
                }
            )
        return out

    def _bm25_index(self, kb_id: str):
        """（带缓存的）BM25 索引；chunk 数量或最大 created_at 变化时重建

        索引字段 = 文档名 + header_path + 正文。
        为什么不能只索引正文：像 §6.3「审批权限」那张表，正文几乎只有数字和竖线，
        字面信息极稀薄；「差旅费」这类关键词其实来自文档名。
        实测（scripts/diagnose_defect_a.py）：仅正文时§6.3 排第 5，
        加上文档名 + header_path 后排第 3。
        """
        db = SessionLocal()
        try:
            rows = (
                db.query(Chunk, Document.name)
                .join(Document, Chunk.document_id == Document.id)
                .filter(
                    Document.kb_id == kb_id,
                    Chunk.status == ChunkStatus.ACTIVE.value,
                )
                .all()
            )
            signature = (len(rows), max((c.created_at or "" for c, _ in rows), default=""))

            cached = _BM25_CACHE.get(kb_id)
            if cached and cached[0] == signature:
                return cached[1]

            payload = {}
            docs = []
            for c, doc_name in rows:
                # 索引字段：文档名 + 章节路径 + 正文
                docs.append((c.id, f"{doc_name} {c.header_path or ''} {c.content}"))
                payload[c.id] = {
                    "content": c.content,
                    "metadata": {
                        "document_id": c.document_id,
                        "header_path": c.header_path or "",
                        "sequence": c.sequence,
                        "status": c.status,
                    },
                }

            index = (BM25().fit(docs), payload) if docs else None
            with _BM25_LOCK:
                _BM25_CACHE[kb_id] = (signature, index)
            return index
        finally:
            db.close()

    def _attach_neighbors(self, results: List[Dict], limit: int = 3) -> None:
        """给前 limit 条结果补上同文档的相邻小节（前后各最多一个）。

        就地修改 results，邻居放在 hit["neighbors"]，引用编号不变——它属于
        同一条检索命中的上下文，不是新的引用来源。
        """
        if not results:
            return

        targets = [r for r in results[:limit] if r["source"] == "document"]
        if not targets:
            return

        db = SessionLocal()
        try:
            for hit in targets:
                meta = hit.get("metadata") or {}
                doc_id = meta.get("document_id")
                seq = meta.get("sequence")
                if doc_id is None or seq is None:
                    hit["neighbors"] = []
                    continue

                rows = (
                    db.query(Chunk)
                    .filter(
                        Chunk.document_id == doc_id,
                        Chunk.sequence.in_([int(seq) - 1, int(seq) + 1]),
                        Chunk.status == ChunkStatus.ACTIVE.value,
                    )
                    .order_by(Chunk.sequence)
                    .all()
                )
                hit["neighbors"] = [
                    {
                        "chunk_id": c.id,
                        "header_path": c.header_path or "",
                        "content": c.content,
                        "sequence": c.sequence,
                    }
                    for c in rows
                    if c.id != hit["id"]
                ]
        finally:
            db.close()

    def _query_collection(
        self, kb_id: str, collection_type: str, query_embedding, top_k: int, source: str
    ) -> List[Dict]:
        collection = self.get_or_create_collection(kb_id, collection_type)
        total = collection.count()
        if total == 0:
            return []

        raw = collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, total),
        )

        out = []
        for i, doc_id in enumerate(raw["ids"][0]):
            distance = raw["distances"][0][i]
            metadata = raw["metadatas"][0][i] or {}
            out.append(
                {
                    "id": doc_id,
                    "content": raw["documents"][0][i],
                    "distance": distance,
                    "similarity": 1.0 - distance,
                    "metadata": metadata,
                    "header_path": metadata.get("header_path", ""),
                    "source": source,
                }
            )
        return out

    # ---------- 重建与一致性 ----------

    def rebuild_index(self, kb_id: str) -> int:
        """清空某知识库的向量集合，从 SQLite 全量重建（返回重建条数）"""
        db = SessionLocal()
        try:
            chunks = (
                db.query(Chunk)
                .join(Document, Chunk.document_id == Document.id)
                .filter(
                    Document.kb_id == kb_id,
                    Chunk.status == ChunkStatus.ACTIVE.value,
                )
                .all()
            )

            self.drop_collections(kb_id)
            self.ensure_collections(kb_id)

            payload = [
                {
                    "id": c.id,
                    "content": c.content,
                    "metadata": {
                        "document_id": c.document_id,
                        "header_path": c.header_path or "",
                        "status": c.status,
                        "sequence": c.sequence,
                    },
                }
                for c in chunks
            ]

            if payload:
                self.add_chunks(kb_id, payload)
                for c in chunks:
                    c.vector_id = c.id
                db.commit()

            return len(payload)
        finally:
            db.close()

    def consistency_check(self, kb_id: str, verbose: bool = True) -> Dict:
        """检查 SQLite 与 Chroma 是否一致

        返回 {"sqlite", "chroma", "ok"}；ok 表示两边条数相同且 vector_id 都已回写。
        """
        db = SessionLocal()
        try:
            rows = (
                db.query(Chunk.id, Chunk.vector_id)
                .join(Document, Chunk.document_id == Document.id)
                .filter(
                    Document.kb_id == kb_id,
                    Chunk.status == ChunkStatus.ACTIVE.value,
                )
                .all()
            )
        finally:
            db.close()

        sqlite_count = len(rows)
        missing_vector_id = sum(1 for _, vid in rows if not vid)
        chroma_count = self.collection_count(kb_id, DOCUMENTS)

        ok = sqlite_count == chroma_count and missing_vector_id == 0

        if verbose:
            mark = "✓ PASS" if ok else "✗ FAIL"
            print(
                f"[Consistency] {kb_id}: "
                f"sqlite={sqlite_count} chroma={chroma_count} "
                f"missing_vector_id={missing_vector_id} - {mark}"
            )

        return {
            "sqlite": sqlite_count,
            "chroma": chroma_count,
            "missing_vector_id": missing_vector_id,
            "ok": ok,
        }


# ---------- 进程内共享的实例 ----------
# 构造 VectorStore 要加载嵌入模型：进程里第一次约 40–50 秒（冷启动），之后每次约 1–4 秒
# （实测，见 docs/adr/0001-技术选型验证.md）。如果每个请求都 new 一个，首个请求要卡几十秒，
# 之后每个请求还要白多花几秒并重复占用内存，所以进程里只建一个、大家共用。
# 加锁是因为 FastAPI 的同步接口跑在线程池里，首批并发请求可能同时走到构造这一步。
_store_lock = threading.Lock()


@lru_cache(maxsize=1)
def _build_vector_store() -> "VectorStore":
    return VectorStore()


def get_vector_store() -> "VectorStore":
    """取进程内共享的 VectorStore（第一次调用时才构造）。

    注意：位置取自第一次构造时的 settings.chroma_path；之后改配置不会重建，
    需要换库（比如跑独立实验）请重启进程，或在测试里调用 reset_vector_store()。
    """
    with _store_lock:
        return _build_vector_store()


def reset_vector_store() -> None:
    """丢弃共享实例（测试用）"""
    with _store_lock:
        _build_vector_store.cache_clear()
