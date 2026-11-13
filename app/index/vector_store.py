from typing import List, Dict
import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import settings
from app.llm.client import get_embeddings


class VectorStore:
    """向量存储管理"""

    def __init__(self):
        # 初始化 Chroma 客户端（持久化到 D 盘）
        self.client = chromadb.PersistentClient(
            path=settings.chroma_path,
            settings=ChromaSettings(anonymized_telemetry=False)
        )
        self.embeddings = get_embeddings()

    def get_or_create_collection(self, kb_id: str, collection_type: str):
        """
        获取或创建集合
        collection_type: "documents" 或 "experiences"
        """
        collection_name = f"{kb_id}_{collection_type}"
        return self.client.get_or_create_collection(
            name=collection_name,
            metadata={"kb_id": kb_id, "type": collection_type}
        )

    def add_chunks(self, kb_id: str, chunks: List[Dict]):
        """
        批量添加 chunk 到文档集合
        chunks: [{"id": "...", "content": "...", "metadata": {...}}, ...]
        """
        if not chunks:
            return

        collection = self.get_or_create_collection(kb_id, "documents")

        ids = [c["id"] for c in chunks]
        texts = [c["content"] for c in chunks]
        metadatas = [c.get("metadata", {}) for c in chunks]

        # 生成嵌入向量
        embeddings = self.embeddings.embed_documents(texts)

        collection.add(
            ids=ids,
            embeddings=embeddings,
            documents=texts,
            metadatas=metadatas
        )

    def search(self, kb_id: str, query: str, top_k: int = 5,
               include_experiences: bool = False) -> List[Dict]:
        """
        检索（支持文档集合 + 经验集合）
        返回: [{"id": "...", "content": "...", "distance": 0.x, "metadata": {...}}, ...]
        """
        results = []

        # 1. 检索文档集合
        doc_collection = self.get_or_create_collection(kb_id, "documents")
        query_embedding = self.embeddings.embed_query(query)

        doc_results = doc_collection.query(
            query_embeddings=[query_embedding],
            n_results=top_k
        )

        for i in range(len(doc_results["ids"][0])):
            results.append({
                "id": doc_results["ids"][0][i],
                "content": doc_results["documents"][0][i],
                "distance": doc_results["distances"][0][i],
                "metadata": doc_results["metadatas"][0][i],
                "source": "document"
            })

        # 2. 检索经验集合（如果开启）
        if include_experiences:
            exp_collection = self.get_or_create_collection(kb_id, "experiences")
            exp_results = exp_collection.query(
                query_embeddings=[query_embedding],
                n_results=top_k // 2  # 经验结果占一半
            )

            for i in range(len(exp_results["ids"][0])):
                results.append({
                    "id": exp_results["ids"][0][i],
                    "content": exp_results["documents"][0][i],
                    "distance": exp_results["distances"][0][i],
                    "metadata": exp_results["metadatas"][0][i],
                    "source": "experience"
                })

        # 按相似度排序
        results.sort(key=lambda x: x["distance"])
        return results[:top_k]