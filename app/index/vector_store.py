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
    # ---------- 经验集合（Day 26 回灌） ----------

    def upsert_experiences(self, kb_id: str, items: List[Dict]) -> List[str]:
        """把已验证经验写入经验集合。items: [{"id", "content", "metadata"}]

        **必须显式传 embeddings**：Chroma 若没收到 embedding 会用它自带的默认嵌入函数
        （维度与我们 bge-small-zh 不同），写入不报错，检索结果是乱序的「都像」，
        这类 bug 极难定位 —— `add_chunks` 那边也是显式传的，保持一致。

        以经验 id 作向量 id → 天然幂等：重放同一条经验只会覆盖，不会产生第二条。
        """
        if not items:
            return []
        collection = self.get_or_create_collection(kb_id, EXPERIENCES)
        ids = [item["id"] for item in items]
        texts = [item["content"] for item in items]
        collection.upsert(
            ids=ids,
            embeddings=self.embeddings.embed_documents(texts),
            documents=texts,
            metadatas=[item.get("metadata", {}) for item in items],
        )
        return ids

    def delete_experiences(self, kb_id: str, ids: List[str]) -> int:
        """从经验集合删除（幂等：删不存在的 id 不报错）。返回请求删除的条数。"""
        ids = [i for i in ids if i]
        if not ids:
            return 0
        self.get_or_create_collection(kb_id, EXPERIENCES).delete(ids=ids)
        return len(ids)

    def delete_chunks(self, kb_id: str, ids: List[str]) -> int:
        """从文档集合删除这些 chunk 的向量（幂等：删不存在的 id 不报错）。

        删文档时用。**调用顺序很重要**：先删向量、再删 SQLite 行。
        反过来的话，Chroma 删失败就会留下孤儿向量——那是唯一无法从 SQLite
        重建出来的状态（向量可以重建，孤儿不行）。
        """
        ids = [i for i in ids if i]
        if not ids:
            return 0
        self.get_or_create_collection(kb_id, DOCUMENTS).delete(ids=ids)
        return len(ids)

    # ---------- 文档 chunk 状态（Day 29） ----------

    def update_chunk_status(self, kb_id: str, chunk_ids: List[str], status: str) -> int:
        """只改文档集合里这些 chunk 的 metadata.status，**不重算向量**。

        Day 29 把旧版 chunk 标成 `pending_review` 时必须调用它：检索时的
        `where={"status":"active"}` 读的是 Chroma metadata，只改 SQLite 的话
        旧内容照样进 prompt（新旧两版同时出现，比不标更糟）。

        Chroma 的 `update` 会**整体替换** metadata，所以先取原 metadata 再合并，
        避免把 document_id / header_path / sequence 冲掉。
        """
        ids = [i for i in chunk_ids if i]
        if not ids:
            return 0
        collection = self.get_or_create_collection(kb_id, DOCUMENTS)
        got = collection.get(ids=ids, include=["metadatas"])
        found_ids = got.get("ids") or []
        metadatas = got.get("metadatas") or []
        update_ids, update_metas = [], []
        for i, cid in enumerate(found_ids):
            meta = dict(metadatas[i] or {}) if i < len(metadatas) else {}
            meta["status"] = status
            update_ids.append(cid)
            update_metas.append(meta)
        if update_ids:
            collection.update(ids=update_ids, metadatas=update_metas)
        return len(update_ids)

    # ---------- 检索 ----------

    def search(
        self,
        kb_id: str,
        query: str,
        top_k: int = 5,
        include_experiences: Optional[bool] = None,
        hybrid: Optional[bool] = None,
    ) -> List[Dict]:
        """检索文档集合（可选叠加经验集合）

        返回: [{"id", "content", "distance", "similarity", "metadata", "source",
                "header_path", "merge_score"}, ...]
        cosine 距离下 similarity = 1 - distance，范围 [-1, 1]，越接近 1 越相似。

        include_experiences：None = 取 `settings.retrieval_include_experiences`（Day 27 默认开）。

        hybrid（Day 10 缺陷 A 的修复）：向量召回 + BM25 词面召回，RRF 融合。
        「差旅费要报销 8000 元，审批走哪一级」中的 §6.3 审批权限在纯向量下排第 9，
        融合后进 top-5。

        为什么没有「邻段扩展」：实现过一版（按 sequence±1 补相邻小节），
        7 个问法上实测救援 0 例（scripts/judge_defect_b.py），学习集 40 题
        0 题判定变化——无收益且扩大上文与误答面，已删除（见 ADR 0004）。
        """
        hybrid = settings.retrieval_hybrid if hybrid is None else hybrid
        include_experiences = (
            settings.retrieval_include_experiences
            if include_experiences is None
            else include_experiences
        )

        query_embedding = self.embeddings.embed_query(query)
        candidate_k = max(top_k * 3, 10)

        doc_hits = self._query_collection(
            kb_id,
            DOCUMENTS,
            query_embedding,
            candidate_k,
            source="document",
            # Day 29：pending_review 的旧 chunk 还在集合里（不删，便于人工判「其实没过时」），
            # 但必须退出检索，否则新旧两版内容会同时进 prompt
            where={"status": ChunkStatus.ACTIVE.value},
        )

        if hybrid:
            doc_hits = self._fuse_with_lexical(kb_id, query, doc_hits, candidate_k)

        if not include_experiences:
            return doc_hits[:top_k]

        exp_collection = self.get_or_create_collection(kb_id, EXPERIENCES)
        if exp_collection.count() == 0:
            return doc_hits[:top_k]

        exp_hits = self._query_collection(
            kb_id,
            EXPERIENCES,
            query_embedding,
            max(3, top_k),          # 经验集合很小，多取几条再让权重决定去留
            source="experience",
        )
        if not exp_hits:
            return doc_hits[:top_k]

        return self._merge_with_experiences(doc_hits, exp_hits, top_k)

    def _merge_with_experiences(
        self, doc_hits: List[Dict], exp_hits: List[Dict], top_k: int
    ) -> List[Dict]:
        """文档 + 经验按「等效相似度」加权合并（Day 27，计划 §Day 27 的 w=1.2）。

        排序分：
        - 文档向量命中：`similarity`（真实余弦）；
        - 文档 BM25-only 命中：本次文档召回里**最高**的 similarity。
          它没有余弦分（词面分与余弦不可比），若按 0 计会被经验全面压下去，
          Day 10 修的「§6.3 审批表进 top-3」会静默回归；给同一个值则它们之间
          保持原 RRF 顺序（Python 稳定排序）。
        - 经验命中：`similarity × experience_weight × (needs_review ? penalty : 1)`。

        为什么不「经验一律排最前」：经验集合里可能有与当前问题无关的条目，
        相似度 0.2 的无关经验压过文档里 0.9 的相关段落，会把回答带偏。
        """
        vector_sims = [
            h["similarity"] for h in doc_hits if h.get("similarity") is not None
        ]
        lexical_fallback = max(vector_sims) if vector_sims else 0.0

        scored: List[tuple] = []
        for hit in doc_hits:
            sim = hit.get("similarity")
            scored.append((lexical_fallback if sim is None else sim, hit))

        for hit in exp_hits:
            sim = float(hit.get("similarity") or 0.0)
            weight = settings.experience_weight
            if (hit.get("metadata") or {}).get("needs_review"):
                weight *= settings.needs_review_penalty
            scored.append((sim * weight, hit))

        # 稳定排序：分数相同时保持原顺序（文档侧的顺序已由 RRF 决定）
        scored.sort(key=lambda pair: pair[0], reverse=True)

        merged = []
        for score, hit in scored[:top_k]:
            hit["merge_score"] = round(score, 4)
            merged.append(hit)
        return merged

    # ---------- 经验集合专用检索（Day 28/29） ----------

    def search_experiences(self, kb_id: str, query: str, top_k: int = 3) -> List[Dict]:
        """只在经验集合里检索。**不混文档、不加权重**。

        与 `search()` 的区别：`search()` 回答的是「回答问题该用什么资料」；
        这里回答的是「有没有相关经验」，所以不做加权合并、也不截混合排序。
        Day 28 用它给新 chunk 找对照经验，Day 29 的过时判断也会用。
        """
        collection = self.get_or_create_collection(kb_id, EXPERIENCES)
        if collection.count() == 0:
            return []
        query_embedding = self.embeddings.embed_query(query)
        return self._query_collection(
            kb_id, EXPERIENCES, query_embedding, top_k, source="experience"
        )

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

    def _query_collection(
        self,
        kb_id: str,
        collection_type: str,
        query_embedding,
        top_k: int,
        source: str,
        where: Optional[Dict] = None,
    ) -> List[Dict]:
        collection = self.get_or_create_collection(kb_id, collection_type)
        total = collection.count()
        if total == 0:
            return []

        raw = collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, total),
            **({"where": where} if where else {}),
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

    def rebuild_index(self, kb_id: str, include_experiences: bool = True) -> int:
        """清空某知识库的向量集合并从 SQLite 全量重建（返回重建的 chunk 条数）。

        `include_experiences=True`（默认）：文档集重建后，把 `verified` 经验也从 SQLite
        重灌回经验集合。这是「SQLite 是唯一事实源」的题中之义 —— 删了应该能重建。

        为什么以前漏了：`drop_collections(kb_id)` 会把 documents 与 experiences **两个
        集合一起删**，而重建只写了 chunk。结果 verified 经验在检索里消失，
        「重建后回答不变」必然失败，且症状像「重建破坏了数据」。
        """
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

            if include_experiences:
                self._rebuild_experiences(db, kb_id)

            return len(payload)
        finally:
            db.close()

    def _rebuild_experiences(self, db, kb_id: str) -> int:
        """把该库所有 verified 经验重灌回经验集合，返回条数。

        与正常回灌走同一份 payload 生成逻辑（`injection.worker._experience_payload`），
        避免「重建出来的经验」与「回灌进去的经验」metadata 不一致
        （`needs_review` / `verified_by` / `verified_at` 都在里面）。
        """
        from app.db.enums import ExperienceStatus
        from app.db.models import Experience
        from app.injection.worker import _experience_payload

        experiences = (
            db.query(Experience)
            .filter(
                Experience.kb_id == kb_id,
                Experience.status == ExperienceStatus.VERIFIED.value,
            )
            .all()
        )
        payload = [_experience_payload(exp) for exp in experiences]
        if payload:
            self.upsert_experiences(kb_id, payload)
        return len(payload)

    def consistency_check(self, kb_id: str, verbose: bool = True) -> Dict:
        """检查 SQLite 与 Chroma 是否一致。

        返回 `{"sqlite", "chroma", "chroma_stale", "ok"}`：
        - 比的是**active 数**，不是总条数：Day 29 起旧版 chunk 的向量会故意留着
          （不删，便于人工判「其实没过时」），总条数天然大于 active 数；
        - `chroma_stale` = 有向量但已不是 active 的条数，**大于 0 是预期**，
          但值得在重建/排查时看见。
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
        collection = self.get_or_create_collection(kb_id, DOCUMENTS)
        chroma_total = collection.count()
        active = collection.get(where={"status": ChunkStatus.ACTIVE.value}, include=[])
        chroma_active = len(active.get("ids") or [])
        chroma_stale = chroma_total - chroma_active

        ok = sqlite_count == chroma_active and missing_vector_id == 0

        if verbose:
            mark = "✓ PASS" if ok else "✗ FAIL"
            print(
                f"[Consistency] {kb_id}: "
                f"sqlite={sqlite_count} chroma_active={chroma_active} "
                f"chroma_stale={chroma_stale} missing_vector_id={missing_vector_id} - {mark}"
            )

        return {
            "sqlite": sqlite_count,
            "chroma": chroma_active,
            "chroma_stale": chroma_stale,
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
