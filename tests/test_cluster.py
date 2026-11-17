"""Day 12 缺口聚类（两阶段判重）的测试。

测 dedup_decision 的各条路径：精确匹配 / 向量粗筛 / LLM 判同 / LLM 判不同 / LLM 失败降级。
用假 embeddings + monkeypatch judge_same_question，不联网、不加载真实模型。
"""

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, KnowledgeGap
from app.gaps import cluster as cluster_module
from app.gaps.cluster import SameQuestion, cosine_similarity, dedup_decision


class FakeEmbeddings:
    """按文本查表返回向量，让测试能精确控制相似度。"""

    def __init__(self, vecs):
        self.vecs = vecs  # {text: [float]}

    def embed_query(self, text):
        return self.vecs[text]

    def embed_documents(self, texts):
        return [self.vecs[t] for t in texts]


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'cluster.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _add_gap(factory, kb_id, question, cluster_id, status="open"):
    db = factory()
    try:
        gap = KnowledgeGap(
            id=str(uuid.uuid4()), kb_id=kb_id, question=question,
            cluster_id=cluster_id, reason="none", status=status, count=1,
        )
        db.add(gap)
        db.commit()
    finally:
        db.close()


# ---------- 纯函数 ----------


def test_cosine_similarity():
    assert cosine_similarity([1, 0], [1, 0]) == 1.0
    assert cosine_similarity([1, 0], [0, 1]) == 0.0
    assert cosine_similarity([0, 0], [1, 1]) == 0.0  # 零向量不除零


# ---------- dedup_decision 路径 ----------


def test_empty_db_returns_new_cluster(session_factory):
    emb = FakeEmbeddings({})
    decision = dedup_decision(session_factory(), "kb1", "新问题？", emb, llm=object())
    assert decision["matched"] is False
    assert decision["evidence"]["stage"] == "empty"


def test_exact_match_merges(session_factory):
    _add_gap(session_factory, "kb1", "年假几天", "c1")
    emb = FakeEmbeddings({})
    decision = dedup_decision(session_factory(), "kb1", "年假几天？", emb, llm=object())
    assert decision["matched"] is True
    assert decision["cluster_id"] == "c1"
    assert decision["evidence"]["stage"] == "exact"


def test_vector_below_tau_returns_new_cluster(session_factory):
    _add_gap(session_factory, "kb1", "远程办公补贴每天多少钱", "c1")
    emb = FakeEmbeddings({
        "远程办公补贴每天多少钱": [1, 0],
        "实习生要不要交社保": [0, 1],  # 正交 → 相似度 0 < tau
    })
    decision = dedup_decision(session_factory(), "kb1", "实习生要不要交社保", emb,
                              llm=object(), tau_low=0.5)
    assert decision["matched"] is False
    assert decision["evidence"]["stage"] == "vector"


def test_llm_says_same_merges(session_factory, monkeypatch):
    _add_gap(session_factory, "kb1", "远程办公补贴每天多少钱", "c1")
    emb = FakeEmbeddings({
        "远程办公补贴每天多少钱": [1, 0],
        "在家上班一天给多少钱": [1, 0],  # 相同向量 → 相似度 1.0
    })
    monkeypatch.setattr(
        cluster_module, "judge_same_question",
        lambda a, b, llm: SameQuestion(same=True, reason="同义"),
    )
    decision = dedup_decision(session_factory(), "kb1", "在家上班一天给多少钱", emb,
                              llm=object(), tau_low=0.5)
    assert decision["matched"] is True
    assert decision["cluster_id"] == "c1"
    assert decision["evidence"]["stage"] == "llm"
    assert decision["evidence"]["matched"] is True


def test_llm_says_different_returns_new_cluster(session_factory, monkeypatch):
    _add_gap(session_factory, "kb1", "远程办公补贴每天多少钱", "c1")
    emb = FakeEmbeddings({
        "远程办公补贴每天多少钱": [1, 0],
        "远程办公每月补贴上限是多少": [1, 0],  # 高相似度，但 LLM 判不同
    })
    monkeypatch.setattr(
        cluster_module, "judge_same_question",
        lambda a, b, llm: SameQuestion(same=False, reason="属性不同"),
    )
    decision = dedup_decision(session_factory(), "kb1", "远程办公每月补贴上限是多少", emb,
                              llm=object(), tau_low=0.5)
    assert decision["matched"] is False
    assert decision["evidence"]["stage"] == "llm"
    assert decision["evidence"]["matched"] is False


def test_llm_failure_falls_back_to_new_cluster_with_dedup_failed(session_factory, monkeypatch):
    """判重失败 → 当新簇 + 标 dedup_failed，绝不丢缺口（Claude Day 12 意见 8）。"""
    _add_gap(session_factory, "kb1", "远程办公补贴每天多少钱", "c1")
    emb = FakeEmbeddings({
        "远程办公补贴每天多少钱": [1, 0],
        "在家上班一天给多少钱": [1, 0],
    })

    def boom(a, b, llm):
        raise RuntimeError("LLM 超时")

    monkeypatch.setattr(cluster_module, "judge_same_question", boom)
    decision = dedup_decision(session_factory(), "kb1", "在家上班一天给多少钱", emb,
                              llm=object(), tau_low=0.5)
    assert decision["matched"] is False
    assert decision["evidence"]["dedup_failed"] is True
    assert decision["cluster_id"]  # 仍有新簇 id，缺口不会丢


def test_same_cluster_uses_max_similarity_over_all_questions(session_factory, monkeypatch):
    """粗筛对簇内所有问题取最大相似度，LLM 只跟最相似的那条比（Claude 意见 3）。"""
    _add_gap(session_factory, "kb1", "远程办公补贴每天多少钱", "c1")
    _add_gap(session_factory, "kb1", "在家上班一天给多少钱", "c1")  # 同簇第二条
    emb = FakeEmbeddings({
        "远程办公补贴每天多少钱": [0, 1],  # 与新问题正交
        "在家上班一天给多少钱": [1, 0],   # 与新问题相同
        "在家办公每天给多少钱": [1, 0],
    })
    seen = []

    def judge(a, b, llm):
        seen.append(b)  # 记录 LLM 实际和哪条比
        return SameQuestion(same=True, reason="同义")

    monkeypatch.setattr(cluster_module, "judge_same_question", judge)
    decision = dedup_decision(session_factory(), "kb1", "在家办公每天给多少钱", emb,
                              llm=object(), tau_low=0.5)
    assert decision["matched"] is True
    assert decision["cluster_id"] == "c1"
    assert seen == ["在家上班一天给多少钱"]  # 只和相似度最高的那一条比，而不是每条都比
