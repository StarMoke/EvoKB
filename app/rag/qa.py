import uuid
from typing import Dict, List

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from app.db.models import QARecord
from app.db.session import SessionLocal
from app.index.vector_store import VectorStore
from app.llm.client import get_llm


class RAGEngine:
    """RAG 问答引擎"""

    def __init__(self):
        self.vector_store = VectorStore()
        self.llm = get_llm()

    def ask(self, kb_id: str, question: str, top_k: int = 5) -> Dict:
        """
        RAG 问答
        返回: {
            "answer": "...",
            "citations": [...],
            "confidence": 0-100,
            "is_gap": bool
        }
        """
        # 1. 检索相关 chunks
        results = self.vector_store.search(kb_id, question, top_k=top_k)

        if not results:
            return self._handle_no_context(kb_id, question)

        # 2. 计算 confidence（最高相似度，Chroma 距离 → 相似度）
        # Chroma 返回的 distance 是 L2 距离，转成相似度：1 - distance
        # 取最高相似度（最接近的 chunk）
        similarities = [1 - r["distance"] for r in results]
        max_similarity = max(similarities)
        confidence = int(max_similarity * 100)

        # 3. 构建上下文
        context = "\n\n".join([
            f"[文档片段 {i+1}]\n{r['content']}"
            for i, r in enumerate(results)
        ])

        # 4. LLM 生成答案
        prompt = ChatPromptTemplate.from_messages([
            ("system", """你是企业知识库助手。根据检索到的文档片段回答用户问题。

规则：
1. 只根据给定的文档片段回答，不要编造
2. 如果文档片段不包含答案，回答"我不知道"
3. 回答要准确、简洁，引用原文时加引号

文档片段：
{context}"""),
            ("user", "{question}")
        ])

        chain = prompt | self.llm | StrOutputParser()
        answer = chain.invoke({"context": context, "question": question})

        # 5. 判断是否缺口（confidence < 0.7 或 LLM 明确表示不知道）
        is_gap = (
            confidence < 70 or
            "我不知道" in answer or
            "未找到" in answer or
            "不清楚" in answer
        )

        # 6. 构建引用列表
        citations = [
            {
                "chunk_id": r["id"],
                "content": r["content"][:200] + "..." if len(r["content"]) > 200 else r["content"],
                "source": r["source"]
            }
            for r in results
        ]

        # 7. 保存问答记录
        self._save_qa_record(kb_id, question, answer, citations, confidence, is_gap)

        return {
            "answer": answer,
            "citations": citations,
            "confidence": confidence,
            "is_gap": is_gap
        }

    def _handle_no_context(self, kb_id: str, question: str) -> Dict:
        """处理检索为空的情况"""
        answer = "我不知道，文档中未找到相关内容。"
        self._save_qa_record(kb_id, question, answer, [], 0, True)

        return {
            "answer": answer,
            "citations": [],
            "confidence": 0,
            "is_gap": True
        }

    def _save_qa_record(self, kb_id: str, question: str, answer: str,
                       citations: List[Dict], confidence: int, is_gap: bool):
        """保存问答记录到数据库"""
        db = SessionLocal()
        try:
            import json
            record = QARecord(
                id=str(uuid.uuid4()),
                kb_id=kb_id,
                question=question,
                answer=answer,
                retrieved_chunks=json.dumps(citations, ensure_ascii=False),
                confidence=confidence,
                is_gap=1 if is_gap else 0
            )
            db.add(record)
            db.commit()
        finally:
            db.close()
