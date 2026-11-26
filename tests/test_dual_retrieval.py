"""Day 27：双集合检索的端到端行为（假向量库 + 捕获 prompt 的假模型，不联网）。

第 4 条验收（Day 9 的 5 道缺口题跑「纠正→审核→回灌→重问」闭环）要真 LLM、
20 多次调用、3–5 分钟，放在 `scripts/check_dual_retrieval.py`，不进单测套件。
本文件只锁三件能离线验的事实：

1. 经验命中进入 citations，且带 `source=experience` + 审核信息；
2. prompt 里**经验与文档长得不一样** —— 这是冲突规则能生效的前提；
3. `needs_review` 的经验在 prompt 与引用里都带「待复核」标记。

注意别写出假绿的测试：单测里的模型是假的，「模型是否真的遵守冲突规则」验不了，
能验的只是「规则文字与来源标识确实进了 prompt」。
"""

import pytest
from langchain_core.runnables import RunnableLambda
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base
from app.rag import qa as qa_module
from app.rag.qa import RAGEngine

EXPERIENCE_ID = "51b67e71-e37b-42f4-8cce-beba3f7edfca"


def doc_hit():
    return {
        "id": "c1",
        "content": "一线城市员工级住宿标准为 500 元/晚",
        "similarity": 0.88,
        "header_path": "第三章 住宿标准",
        "metadata": {"document_id": "d1"},
        "source": "document",
    }


def experience_hit(needs_review=False):
    return {
        "id": EXPERIENCE_ID,
        "content": "一线城市员工级住宿标准为 600 元/晚（2026 年 11 月修订）",
        "similarity": 0.86,
        "header_path": "",
        "metadata": {
            "type": "experience",
            "experience_id": EXPERIENCE_ID,
            "verified_by": "alice",
            "verified_at": "2026-11-25T10:00:00+00:00",
            "needs_review": needs_review,
        },
        "source": "experience",
    }


class FakeStore:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def search(self, kb_id, question, top_k=5, **kwargs):
        self.calls.append({"kb_id": kb_id, "question": question, **kwargs})
        return self.hits[:top_k]


class CapturingLLM:
    """记录真正发给模型的 prompt，用来断言「规则与来源标识进没进上下文」。"""

    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    def as_runnable(self):
        def _run(messages):
            self.prompts.append(str(messages))
            return self.answer

        return RunnableLambda(_run)

    @property
    def prompt(self):
        return "\n".join(self.prompts)


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'dual.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(qa_module, "SessionLocal", factory)
    return factory


def build_engine(hits, answer, session_factory):
    engine = RAGEngine.__new__(RAGEngine)      # 跳过 __init__，不加载真实模型
    engine.vector_store = FakeStore(hits)
    llm = CapturingLLM(answer)
    engine.llm = llm.as_runnable()
    return engine, llm


# ---------- 1. 经验进入引用 ----------


def test_experience_hit_becomes_experience_citation(session_factory):
    """经验已回灌 → 提问时它会进检索结果，被引用时 citations 带经验来源与审核人。"""
    engine, _ = build_engine(
        [doc_hit(), experience_hit()],
        "一线城市员工级住宿标准是 600 元/晚 [2]。",
        session_factory,
    )

    result = engine.ask("kb1", "一线城市员工住宿标准是多少？", persist=False)

    cites = result["citations"]
    assert len(cites) == 1
    assert cites[0]["source"] == "experience"
    assert cites[0]["experience_id"] == EXPERIENCE_ID
    assert cites[0]["verified_by"] == "alice"
    assert cites[0]["doc_name"] == "已验证经验"


def test_ask_enables_experiences_by_default(session_factory):
    """默认（include_experiences=None）必须去查经验集合，Day 31 的对照靠显式 False 关闭。"""
    engine, _ = build_engine([doc_hit(), experience_hit()], "不知道 [1]。", session_factory)

    engine.ask("kb1", "住宿标准？", persist=False)
    assert engine.vector_store.calls[-1]["include_experiences"] is None   # None = 取配置

    engine.ask("kb1", "住宿标准？", persist=False, include_experiences=False)
    assert engine.vector_store.calls[-1]["include_experiences"] is False


# ---------- 2. prompt 里两种来源要分得开 ----------


def test_prompt_marks_experience_and_document_separately(session_factory):
    """冲突规则的前提：上下文里「文档」与「经验」必须形不同、编号可引。"""
    engine, llm = build_engine(
        [doc_hit(), experience_hit()],
        "600 元/晚 [2]。",
        session_factory,
    )

    engine.ask("kb1", "一线城市员工住宿标准是多少？", persist=False)

    prompt = llm.prompt
    assert "《未知文档》" in prompt or "《HR-" in prompt       # 文档侧渲染
    assert f"【已验证经验 #{EXPERIENCE_ID[:8]}" in prompt       # 经验侧渲染（带短 id）
    assert "审核人 alice" in prompt


def test_prompt_carries_conflict_rule(session_factory):
    """规则文字确实进了 system prompt —— 否则模型无从「以经验为准」。"""
    engine, llm = build_engine([doc_hit(), experience_hit()], "[1]。", session_factory)

    engine.ask("kb1", "住宿标准？", persist=False)

    prompt = llm.prompt
    assert "以经验为准" in prompt
    assert "与文档存在差异" in prompt
    assert "待复核" in prompt


# ---------- 3. 待复核经验要能被识别 ----------


def test_needs_review_experience_is_marked_in_prompt_and_citation(session_factory):
    """待复核经验：prompt 标「（待复核）」，引用里 needs_review=True（界面显示「待复核」）。"""
    engine, llm = build_engine(
        [doc_hit(), experience_hit(needs_review=True)],
        "该经验待复核，600 元/晚 [2]。",
        session_factory,
    )

    result = engine.ask("kb1", "住宿标准？", persist=False)

    assert "（待复核）" in llm.prompt
    assert result["citations"][0]["source"] == "experience"
    assert result["citations"][0]["needs_review"] is True
