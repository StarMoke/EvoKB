#!/usr/bin/env python3
"""
Day 5: 验证检索精度
测试 RAG 问答效果
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.rag.qa import RAGEngine  # noqa: E402


def test_retrieval(kb_id: str):
    """测试检索"""
    engine = RAGEngine()

    # 测试问题集（来自入库文档）
    test_questions = [
        "员工差旅如何申请？",
        "一线城市住宿标准是多少？",
        "年假有多少天？",
        "迟到30分钟怎么处理？",
        "费用报销的时限是多久？",
    ]

    print(f"知识库 ID: {kb_id}\n")

    for q in test_questions:
        result = engine.ask(kb_id, q, top_k=3)
        print(f"Q: {q}")
        print(f"Confidence: {result['confidence']}")
        print(f"Is Gap: {result['is_gap']}")
        print(f"Answer: {result['answer'][:100]}...\n")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        kb_id = sys.argv[1]
        test_retrieval(kb_id)
    else:
        print("Usage: python test_retrieval.py <kb_id>")
        print("先运行 upload_corpus.py 获取 kb_id")
