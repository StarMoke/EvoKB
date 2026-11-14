import json
import re
import uuid
from typing import Dict, List, Optional

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from app.db.models import Document, QARecord
from app.db.session import SessionLocal
from app.index.vector_store import VectorStore
from app.llm.client import get_llm

NO_ANSWER = "我不知道"
CITATION_RE = re.compile(r"\[(\d+)\]")

SYSTEM_PROMPT = """你是企业知识库助手。请严格根据给定资料回答问题。

规则：
1. 只使用资料中的内容，禁止编造、推测、补全
2. 每条结论后面用方括号标注来源编号，例如：住宿标准为每晚 500 元 [1]
3. 如果资料里没有能回答问题的内容，只输出一句话：我不知道
4. 不要输出"根据资料显示"之类的开场白，直接给结论

资料：
{context}"""

def parse_citations(answer: str, results: List[Dict], doc_names: Dict[str, str]) -> List[Dict]:
    """把答案里的 [n] 映射回检索片段，只返回真正被引用到的（results[0] 对应 [1]）"""
    used: List[int] = []
    for match in CITATION_RE.finditer(answer or ""):
        idx = int(match.group(1))
        if 1 <= idx <= len(results) and idx not in used:
            used.append(idx)

    citations = []
    for idx in used:
        r = results[idx - 1]
        content = r["content"]
        citations.append({
            "ref": idx,
            "chunk_id": r["id"],
            "doc_name": doc_names.get(r["metadata"].get("document_id", ""), ""),
            "header_path": r.get("header_path", ""),
            "similarity": round(float(r.get("similarity", 0.0)), 4),
            "snippet": content[:200] + ("..." if len(content) > 200 else ""),
            "source": r["source"],
        })
    return citations

def judge_gap(answer: str, citations: List[Dict]) -> bool:
    """判定本次回答是否算「知识缺口」。

    引用是唯一硬性依据，confidence 不参与裁决（只记录 / 告警）：
    1. LLM 明确说「我不知道」→ 缺口
    2. 没有任何引用 → 缺口（模型漏标引用 = 没有证据，哪怕相似度很高也不算答好）
    3. 其它 → 非缺口
    """
    if NO_ANSWER in (answer or ""):
        return True
    return not citations


def summarize_retrieved(results: List[Dict]) -> List[Dict]:
    """把检索到的全部 top-k 压成可落库的摘要（不存正文，正文在 chunks 表）。

    用途：
    - Day 14 用户纠正时，related_chunks 取自这里（纠正的正是这些片段，§4.3）
    - Day 8/9 分析「检索到了但没引用」「部分回答」等情况
    """
    return [
        {
            "rank": i,
            "chunk_id": r["id"],
            "similarity": round(float(r.get("similarity", 0.0)), 4),
            "source": r.get("source", "document"),
            "document_id": (r.get("metadata") or {}).get("document_id", ""),
            "header_path": r.get("header_path", ""),
        }
        for i, r in enumerate(results, 1)
    ]


class RAGEngine:
    """RAG 问答引擎（带引用溯源）"""

    def __init__(self):
        self.vector_store = VectorStore()
        self.llm = get_llm()

    def ask(self, kb_id: str, question: str, top_k: int = 5) -> Dict:
        results = self.vector_store.search(kb_id, question, top_k=top_k)
        if not results:
            return self._handle_no_context(kb_id, question)

        doc_names = self._load_doc_names(results)
        confidence = int(max(float(r.get("similarity", 0.0)) for r in results) * 100)

        # 编号 + 文档名 + 章节路径 + 正文
        context = "\n\n".join(
            f"[{i}] 《{doc_names.get(r['metadata'].get('document_id', ''), '未知文档')}》"
            f"{r.get('header_path', '')}\n{r['content']}"
            for i, r in enumerate(results, 1)
        )

        prompt = ChatPromptTemplate.from_messages([
            ("system", SYSTEM_PROMPT),
            ("user", "{question}"),
        ])
        chain = prompt | self.llm | StrOutputParser()
        answer = chain.invoke({"context": context, "question": question})

        citations = parse_citations(answer, results, doc_names)
        is_gap = judge_gap(answer, citations)

        self._save_qa_record(
            kb_id, question, answer, citations, confidence, is_gap,
            retrieved=summarize_retrieved(results),
        )

        return {
            "answer": answer,
            "citations": citations,
            "confidence": confidence,
            "is_gap": is_gap,
        }

    def _load_doc_names(self, results: List[Dict]) -> Dict[str, str]:
        doc_ids = {
            r["metadata"].get("document_id")
            for r in results
            if r["metadata"].get("document_id")
        }
        if not doc_ids:
            return {}
        db = SessionLocal()
        try:
            rows = db.query(Document).filter(Document.id.in_(doc_ids)).all()
            return {d.id: d.name for d in rows}
        finally:
            db.close()

    def _handle_no_context(self, kb_id: str, question: str) -> Dict:
        answer = "我不知道，文档中未找到相关内容。"
        self._save_qa_record(kb_id, question, answer, [], 0, True)
        return {"answer": answer, "citations": [], "confidence": 0, "is_gap": True}

    def _save_qa_record(self, kb_id: str, question: str, answer: str,
                        citations: List[Dict], confidence: int, is_gap: bool,
                        retrieved: Optional[List[Dict]] = None):
        db = SessionLocal()
        try:
            record = QARecord(
                id=str(uuid.uuid4()),
                kb_id=kb_id,
                question=question,
                answer=answer,
                retrieved_chunks=json.dumps(
                    {"citations": citations, "retrieved": retrieved or []}, ensure_ascii=False
                ),
                confidence=confidence,
                is_gap=1 if is_gap else 0,
            )
            db.add(record)
            db.commit()
        finally:
            db.close()
