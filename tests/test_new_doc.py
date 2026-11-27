"""Day 28：新文档入库的三个后处理器（§4.6）。

全部离线：假 `ask`（重问缺口）、假 `vector_store`（经验检索 + 写向量）、
假 `llm`（冲突检测）。真 LLM 的端到端验证在 `scripts/check_new_doc.py`，不进单测套件。

两个容易写出「假绿」的地方（都在下面有用例锁住）：
1. 异常隔离必须造「一条抛、一条正常」——都抛的话分不清「隔离生效」和「根本没跑」；
2. `needs_review` 必须断言**经验向量也被重写**——只改数据库的话，Day 27 的降权
   与 prompt 标记全读不到，等于白标。
"""

import pytest
from langchain_core.runnables import RunnableLambda
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    Base,
    Chunk,
    Document,
    Experience,
    KnowledgeBase,
    KnowledgeGap,
)
from app.docupdate import handlers as h
from app.prereview.conflict import ChunkVerdict, ConflictVerdict

KB = "kb1"
DOC = "doc1"

# 经验里的原文：冲突检测要求 quote 是参照片段内容的**子串**，否则会被降级成「不确定」
EXP_CONTENT = "一线城市员工级住宿标准为 500 元/晚，超标须事先审批"


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'newdoc.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    db.add(KnowledgeBase(id=KB, name="测试库"))
    db.add(Document(id=DOC, kb_id=KB, name="HR-2024-001-差旅管理制度v2.md",
                    doc_key="HR-2024-001", version=2, status="ready"))
    db.add(Chunk(id="c1", document_id=DOC, content="一线城市员工级住宿标准为 600 元/晚",
                 content_hash="h1", header_path="第三章 住宿标准", sequence=0,
                 status="active"))
    db.add(Chunk(id="c2", document_id=DOC, content="国内出差餐饮补贴为 120 元每天",
                 content_hash="h2", header_path="第四章 补贴", sequence=1,
                 status="active"))
    db.add(Experience(id="e1", kb_id=KB, title="一线城市住宿标准", content=EXP_CONTENT,
                      status="verified", verified_by="alice",
                      verified_at="2026-11-25T10:00:00+00:00", needs_review=0))
    db.commit()
    db.close()
    return factory


@pytest.fixture()
def db(factory):
    session = factory()
    yield session
    session.close()


def add_gap(factory, gap_id, question, cluster_id="cl1"):
    session = factory()
    try:
        session.add(KnowledgeGap(id=gap_id, kb_id=KB, question=question, reason="none",
                                 cluster_id=cluster_id, status="open"))
        session.commit()
    finally:
        session.close()


def gap_row(factory, gap_id):
    session = factory()
    try:
        return session.query(KnowledgeGap).filter(KnowledgeGap.id == gap_id).one()
    finally:
        session.close()


def exp_row(factory, exp_id="e1"):
    session = factory()
    try:
        return session.query(Experience).filter(Experience.id == exp_id).one()
    finally:
        session.close()


class FakeAsk:
    """按 problem -> answer_status 回答；可指定哪些问题抛异常。

    `sources`：回答引用的来源（`document` / `experience`），用于验 `resolved_by` 的归因。
    """

    def __init__(self, answers, error_questions=(), sources=("document",)):
        self.answers = answers
        self.error_questions = set(error_questions)
        self.sources = list(sources)
        self.asked = []

    def __call__(self, kb_id, question):
        self.asked.append(question)
        if question in self.error_questions:
            raise RuntimeError("LLM 超时")
        return {
            "answer_status": self.answers.get(question, "none"),
            "citations": [{"source": s} for s in self.sources],
        }


class FakeStore:
    """经验检索 + 写向量都记下来（写向量用于断言 metadata 同步）。"""

    def __init__(self, hits=None):
        self.hits = hits or []
        self.upserted = []

    def search_experiences(self, kb_id, query, top_k=3):
        return self.hits[:top_k]

    def upsert_experiences(self, kb_id, items):
        self.upserted.extend(items)
        return [i["id"] for i in items]


def exp_hit(similarity=0.9, content=EXP_CONTENT, needs_review=False):
    return {
        "id": "e1",
        "content": content,
        "similarity": similarity,
        "header_path": "",
        "metadata": {
            "type": "experience",
            "experience_id": "e1",
            "title": "一线城市住宿标准",
            "needs_review": needs_review,
        },
        "source": "experience",
    }


class ConflictFakeLLM:
    """返回预设的段落判断；记录被调用次数。"""

    def __init__(self, relation="矛盾", quote="500 元/晚", same_item=True):
        self.relation = relation
        self.quote = quote
        self.same_item = same_item
        self.calls = 0

    def with_structured_output(self, schema, **kwargs):
        def _run(_prompt):
            self.calls += 1
            return ConflictVerdict(verdicts=[
                ChunkVerdict(
                    chunk_no=1,
                    same_item=self.same_item,
                    content_relation=self.relation,
                    quote=self.quote,
                    reason="数值不一致",
                )
            ])

        return RunnableLambda(_run)


# ---------- 处理器 1：重问缺口 ----------


def test_new_doc_resolves_gap(factory, db):
    """核心验收：上传后文档覆盖的缺口 → resolved + new_document。"""
    add_gap(factory, "g1", "一线城市住宿标准是多少？")

    stats = h.recheck_gaps_for_new_doc(
        db, KB, ask=FakeAsk({"一线城市住宿标准是多少？": "full"})
    )

    assert stats["resolved"] == 1
    gap = gap_row(factory, "g1")
    assert gap.status == "resolved"
    assert gap.resolved_by == "new_document"


def test_resolved_label_points_to_knowledge_source(factory, db):
    """`resolved_by` 标的是**知识来自哪里**，不只是「哪件事触发的」。

    真实验收里碰到：上传股权激励文档，却把几条「已被经验解决」的重复缺口也标成
    `new_document` —— 读起来像是那份文档里写了加班/远程办公的规定。
    """
    add_gap(factory, "g_doc", "新文档才有的问题？", cluster_id="cl1")
    add_gap(factory, "g_exp", "经验已经答过的问题？", cluster_id="cl2")

    class MixedAsk:
        def __call__(self, kb_id, question):
            if "新文档" in question:
                return {"answer_status": "full", "citations": [{"source": "document"}]}
            return {"answer_status": "full", "citations": [{"source": "experience"}]}

    h.recheck_gaps_for_new_doc(db, KB, ask=MixedAsk())

    assert gap_row(factory, "g_doc").resolved_by == "new_document"
    assert gap_row(factory, "g_exp").resolved_by == "experience_injected"


def test_still_unanswerable_gap_stays_open(factory, db):
    add_gap(factory, "g1", "股权激励授予价格怎么定？")

    stats = h.recheck_gaps_for_new_doc(db, KB, ask=FakeAsk({}))

    assert stats["resolved"] == 0
    assert gap_row(factory, "g1").status == "open"


def test_ask_failure_is_isolated_per_gap(factory, db):
    """一条缺口抛异常，另一条照常处理（否则分不清「隔离生效」和「根本没跑」）。"""
    add_gap(factory, "g1", "坏问题？", cluster_id="cl1")
    add_gap(factory, "g2", "好问题？", cluster_id="cl2")

    stats = h.recheck_gaps_for_new_doc(
        db, KB,
        ask=FakeAsk({"好问题？": "full"}, error_questions=["坏问题？"]),
    )

    assert stats["resolved"] == 1
    assert gap_row(factory, "g1").status == "open"
    assert gap_row(factory, "g2").status == "resolved"


def test_gap_rechecks_are_capped(factory, db):
    """上限 10：超过的按 created_at 升序截断（这里只验参数语义，用 limit=1）。"""
    add_gap(factory, "g1", "问题一？")
    add_gap(factory, "g2", "问题二？")
    ask = FakeAsk({"问题一？": "full", "问题二？": "full"})

    stats = h.recheck_gaps_for_new_doc(db, KB, ask=ask, limit=1)

    assert stats["total"] == 2          # total 是过滤前，排障时能看出被截掉多少
    assert stats["resolved"] == 1
    assert len(ask.asked) == 1


# ---------- 处理器 2：新 chunk vs 经验 ----------


def test_conflict_marks_experience_needs_review(factory, db):
    store = FakeStore(hits=[exp_hit()])
    llm = ConflictFakeLLM()

    stats = h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=llm
    )

    assert stats["flagged"] == 1
    assert exp_row(factory).needs_review == 1


def test_needs_review_is_synced_to_vector_metadata(factory, db):
    """只改数据库等于没改：Day 27 的降权/prompt 标记读的是 Chroma metadata。"""
    store = FakeStore(hits=[exp_hit()])

    h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=ConflictFakeLLM()
    )

    assert len(store.upserted) == 1
    assert store.upserted[0]["id"] == "e1"
    assert store.upserted[0]["metadata"]["needs_review"] is True


def test_consistent_chunk_leaves_experience_untouched(factory, db):
    store = FakeStore(hits=[exp_hit()])
    llm = ConflictFakeLLM(relation="一致或补充", quote="")

    stats = h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=llm
    )

    assert stats["flagged"] == 0
    assert exp_row(factory).needs_review == 0
    assert store.upserted == []


def test_low_similarity_skips_llm_entirely(factory, db):
    """相似度低于阈值 → 连 LLM 都不调（成本闸）。"""
    store = FakeStore(hits=[exp_hit(similarity=0.3)])
    llm = ConflictFakeLLM()

    stats = h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=llm
    )

    assert stats["checked"] == 0
    assert stats["skipped"] == 2          # 两个 chunk 都被跳过
    assert llm.calls == 0


def test_already_flagged_experience_is_idempotent(factory, db):
    """已经待复核的经验不重复标、也不重复写向量（否则 flagged 计数虚高）。"""
    session = factory()
    try:
        session.query(Experience).filter(Experience.id == "e1").update(
            {"needs_review": 1}
        )
        session.commit()
    finally:
        session.close()
    store = FakeStore(hits=[exp_hit(needs_review=True)])

    stats = h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=ConflictFakeLLM()
    )

    assert stats["flagged"] == 0
    assert store.upserted == []


def test_conflict_check_is_capped_per_document(factory, db):
    """每文档最多检查 limit 个 chunk（对齐 conflict_max_chunks=8）。"""
    store = FakeStore(hits=[exp_hit()])
    llm = ConflictFakeLLM()

    stats = h.check_new_chunks_against_experiences(
        db, KB, DOC, vector_store=store, llm=llm, limit=1
    )

    assert stats["checked"] == 1
    assert llm.calls == 1


# ---------- 总装 ----------


def test_aggregate_isolates_handler_failures(factory, db, monkeypatch):
    """处理器整块抛异常，2/3 照常跑；stale_check 的调用链不能断（Day 29 要靠它）。

    注意：这里要 monkeypatch **处理器函数本身**抛错，而不是让 ask 抛 ——
    ask 抛已经在 `_mark_resolved_if_answerable` 内部吞掉了（那是单条缺口的隔离），
    测不到「总装层」的 try/except。"""
    calls = {}

    def boom(*args, **kwargs):
        raise RuntimeError("处理器 1 整体失败")

    monkeypatch.setattr(h, "recheck_gaps_for_new_doc", boom)
    monkeypatch.setattr(h, "trigger_stale_check",
                        lambda db_, kb, doc, **kw: calls.update(kb=kb, doc=doc)
                        or {"skipped": "first_version"})

    stats = h.run_post_ingest_handlers(
        db, KB, DOC,
        vector_store=FakeStore(hits=[exp_hit()]),
        llm=ConflictFakeLLM(),
        ask=FakeAsk({}),
    )

    assert stats["gaps"] == {"error": "failed"}
    assert stats["conflicts"]["flagged"] == 1     # 处理器 2 不受处理器 1 影响
    assert stats["stale_check"] == {"skipped": "first_version"}
    assert calls == {"kb": KB, "doc": DOC}        # 处理器 3 真被调用（Day 29 的接缝）
    assert exp_row(factory).needs_review == 1
