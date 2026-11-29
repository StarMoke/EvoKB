"""Day 33：`ask()` 要返回检索到的上下文正文。

RAGAS faithfulness 的输入是 `retrieved_contexts`，而 eval 结果文件里原来只有
「引用片段 200 字摘要」。
不把正文带出来，五组打分只能拿摘要凑合，结论会偏。

回归点：这两条一旦断，`eval_test_ctx.json` 里 `contexts` 全空，
faithfulness 会成批「跳过（没有上下文）」，看起来像 RAGAS 坏了。
"""

from langchain_core.globals import set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base
from app.rag import qa as qa_module
from app.rag.qa import RAGEngine


def hits():
    return [
        {"id": "c1", "content": "一线城市员工级住宿标准为 500 元/晚",
         "similarity": 0.92, "header_path": "第三章 住宿标准",
         "metadata": {"document_id": "d1"}, "source": "document"},
        {"id": "c2", "content": "二线城市员工级住宿标准为 350 元/晚",
         "similarity": 0.71, "header_path": "第三章 住宿标准",
         "metadata": {"document_id": "d1"}, "source": "document"},
    ]


class FakeStore:
    def __init__(self, results):
        self.results = results

    def search(self, kb_id, question, top_k=5, **kwargs):
        return self.results[:top_k]


def build_engine(results, answer):
    engine = RAGEngine.__new__(RAGEngine)   # 跳过 __init__，不加载真实模型
    engine.vector_store = FakeStore(results)
    engine.llm = FakeListChatModel(responses=[answer])
    return engine


def isolated_db(tmp_path, monkeypatch):
    set_llm_cache(None)
    engine = create_engine(f"sqlite:///{tmp_path / 'contexts.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(qa_module, "SessionLocal", sessionmaker(bind=engine))


def test_ask_returns_retrieved_contexts(tmp_path, monkeypatch):
    isolated_db(tmp_path, monkeypatch)
    result = build_engine(hits(), "一线城市员工级住宿标准为 500 元/晚 [1]。").ask(
        "kb1", "一线城市住宿标准多少？", persist=False
    )
    assert result["contexts"] == [
        "一线城市员工级住宿标准为 500 元/晚",
        "二线城市员工级住宿标准为 350 元/晚",
    ]


def test_no_retrieval_returns_empty_contexts(tmp_path, monkeypatch):
    """检索为空走 _handle_no_context，这条分支最容易漏改。"""
    isolated_db(tmp_path, monkeypatch)
    result = build_engine([], "我不知道，文档中未找到相关内容。").ask(
        "kb1", "公司年会在哪里举办？", persist=False
    )
    assert result["answer_status"] == "none"
    assert result["contexts"] == []
