"""Day 17 图 2（候选流程）的验收用例。

判据来自计划 Day 17：「用户纠正和管理员补充两个入口都能产生 status = candidate 的记录」。
本文件只覆盖图本身的行为（不经过 HTTP 层）；接口层的用例在 `test_correct.py` /
`test_api_experiences.py`。

全部离线：假 LLM + 假嵌入，不联网。
"""


import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Experience, KnowledgeBase, StatusChange
from app.experiences.extract import CorrectionCandidate, NothingExtractable
from app.graphs import candidate_graph
from app.graphs.candidate_graph import PRE_REVIEW_PLACEHOLDER, run_candidate_graph
from app.prereview.decide import DECISION_FAILED, Decision
from app.prereview.pipeline import build_detail


@pytest.fixture(autouse=True)
def stub_pre_review(monkeypatch):
    """图层的用例不碰真预审（向量库 + LLM）。

    默认桩：pass + 一份最小明细。需要 failed / 抛异常的用例用
 `stub_pre_review.returns` 覆盖。
    真预审的逻辑与落位由 tests/test_prereview_pipeline.py 负责。
    """
    calls = []

    class Stub:
        decision = Decision("pass", "未发现与文档矛盾（测试桩）")
        error = None

        def __call__(self, *args, **kwargs):
            calls.append(kwargs)
            if self.error is not None:
                raise self.error
            return self.decision, build_detail(self.decision)

    stub = Stub()
    stub.calls = calls
    monkeypatch.setattr(candidate_graph, "run_pre_review", stub)
    return stub


class FakeLLM:
    """记录被调了几次；with_structured_output 直接返回预设结果。"""

    def __init__(self, result):
        self.result = result
        self.extract_calls = 0
        self.judge_calls = 0
        self.schema = None
        self.kwargs = None

    def with_structured_output(self, schema, **kwargs):
        from langchain_core.runnables import RunnableLambda

        self.schema = schema
        self.kwargs = kwargs

        def _run(_prompt):
            # 靠 schema 区分「提取」和「比对判断」两种调用
            if getattr(schema, "__name__", "") == "ContentVerdict":
                self.judge_calls += 1
            else:
                self.extract_calls += 1
            return self.result

        return RunnableLambda(_run)

class FakeEmbeddings:
    def __init__(self, similarity=1.0):
        self.similarity = similarity
        self.query_calls = 0

    def embed_query(self, text):
        self.query_calls += 1
        return [1.0, 0.0]

    def embed_documents(self, texts):
        return [[self.similarity, 0.0] for _ in texts]

@pytest.fixture()
def db_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'graph2.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    db.add(KnowledgeBase(id="kb1", name="测试库"))
    db.commit()
    db.close()
    return factory

@pytest.fixture()
def kb_id(db_factory):
    return "kb1"

def rows(db_factory, **filters):
    db = db_factory()
    try:
        query = db.query(Experience)
        for key, value in filters.items():
            query = query.filter(getattr(Experience, key) == value)
        return query.all()
    finally:
        db.close()

def correction_candidate(**over):
    base = {
        "extractable": True,
        "title": "远程办公补贴",
        "content": "每天补贴 30 元",
        "scope": "全员",
        "evidence": ["远程办公每天补贴 30 元"],
    }
    base.update(over)
    return CorrectionCandidate(**base)

# ---------- 计划的验收判据：两个入口都产生 status=candidate ----------

def test_correction_entry_creates_candidate(db_factory, kb_id):
    llm = FakeLLM(correction_candidate())
    state = run_candidate_graph(
        {
            "source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
            "gap_id": None, "related_chunks": ["c1", "c2"],
            "question": "远程办公补贴多少", "answer": "不知道",
            "user_input": "远程办公每天补贴 30 元",
        },
        session_factory=db_factory, llm=llm, embeddings=FakeEmbeddings(),
    )

    assert state["created"] is True
    saved = rows(db_factory, qa_record_id="r1")
    assert len(saved) == 1
    assert saved[0].status == "candidate"          # ← 计划的验收标准
    assert saved[0].source == "correction"
    assert llm.extract_calls == 1                  # correction 走 LLM 提取

def test_manual_entry_creates_candidate(db_factory, kb_id):
    llm = FakeLLM(correction_candidate())
    state = run_candidate_graph(
        {
            "source": "manual", "kb_id": kb_id,
            "manual_title": "一线城市员工级住宿标准",
            "manual_content": "500 元/晚",
            "manual_scope": "一线城市员工级",
            "submitted_by": "alice",
        },
        session_factory=db_factory, llm=llm, embeddings=FakeEmbeddings(),
    )

    assert state["created"] is True
    saved = rows(db_factory, source="manual")
    assert len(saved) == 1
    assert saved[0].status == "candidate"          # ← 计划的验收标准
    assert saved[0].title == "一线城市员工级住宿标准"
    assert saved[0].scope == "一线城市员工级"
    assert saved[0].qa_record_id is None           # manual 没有对应问答
    assert saved[0].gap_id is None                 # 允许为空（§4.3）

def test_manual_entry_never_calls_llm_extract(db_factory, kb_id):
    """管理员给的是结构化字段，不该再让模型「提取」一遍（我们的设计决定）。"""
    llm = FakeLLM(correction_candidate())
    run_candidate_graph(
        {
            "source": "manual", "kb_id": kb_id,
            "manual_title": "标题", "manual_content": "内容",
        },
        session_factory=db_factory, llm=llm, embeddings=FakeEmbeddings(),
    )
    assert llm.extract_calls == 0

def test_manual_scope_defaults_to_all_staff(db_factory, kb_id):
    run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    assert rows(db_factory, source="manual")[0].scope == "全员"

def test_both_entries_produce_candidate_status_from_the_same_graph(db_factory, kb_id):
    run_candidate_graph(
        {"source": "correction", "kb_id": kb_id, "qa_record_id": "r9",
         "question": "q", "answer": "a", "user_input": "纠正内容"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "标题", "manual_content": "内容"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    saved = rows(db_factory)
    assert {r.status for r in saved} == {"candidate"}   # 两个入口同一个结论
    assert {r.source for r in saved} == {"correction", "manual"}


# ==========================================================================
# 以下为第 5 步：失败路径 / evidence 结构 / 占位预审 / 与 Day 16 的边界
# ==========================================================================


def verify_fixture(db_factory):
    """插一条已验证经验（让比对真的需要加载嵌入）。"""
    db = db_factory()
    try:
        db.add(Experience(
            id="v1", kb_id="kb1", title="远程办公补贴", scope="全员",
            content="每天 30 元", source="correction", status="verified",
            evidence="{}",
        ))
        db.commit()
    finally:
        db.close()


class ExplodingEmbeddings:
    def embed_query(self, text):
        raise RuntimeError("嵌入服务不可用")

    def embed_documents(self, texts):
        raise RuntimeError("嵌入服务不可用")


# ---------- 失败路径 ----------


def test_extract_exception_writes_nothing(db_factory, kb_id, monkeypatch):
    """LLM 提取抛异常 → 整条不写，异常向上冒（API 层映 500）。"""
    def boom(*args, **kwargs):
        raise RuntimeError("LLM 超时")

    monkeypatch.setattr(candidate_graph, "extract_with_llm", boom)

    with pytest.raises(RuntimeError):
        run_candidate_graph(
            {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
             "question": "q", "answer": "a", "user_input": "纠正"},
            session_factory=db_factory, llm=FakeLLM(None),
            embeddings=FakeEmbeddings(),
        )

    assert rows(db_factory) == []


def test_nothing_extractable_writes_nothing(db_factory, kb_id):
    """提取结果不可提取 → 不写库，NothingExtractable 向上冒（API 层映 422）。"""
    empty = correction_candidate(extractable=False, title="", content="", evidence=[])

    with pytest.raises(NothingExtractable):
        run_candidate_graph(
            {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
             "question": "q", "answer": "a", "user_input": "不对，再想想"},
            session_factory=db_factory, llm=FakeLLM(empty),
            embeddings=FakeEmbeddings(),
        )

    assert rows(db_factory) == []


def test_compare_failure_still_saves_candidate_with_null_relation(db_factory, kb_id):
    """比对失败不能丢候选：关系置 None + compare_failed=True，交人工判断。"""
    verify_fixture(db_factory)

    state = run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "远程办公补贴", "manual_content": "每天 50 元"},
        session_factory=db_factory, llm=FakeLLM(None),
        embeddings=ExplodingEmbeddings(),
    )

    assert state["created"] is True
    saved = rows(db_factory, status="candidate")
    assert len(saved) == 1                    # 候选照常保存
    assert saved[0].relation is None          # 不是 "new"！
    assert saved[0].target_experience_id is None

    evidence = json.loads(saved[0].evidence)
    assert evidence["compare"]["compare_failed"] is True
    assert "比对失败" in evidence["compare"]["reason"]


def test_integrity_error_returns_existing_candidate(db_factory, kb_id):
    """并发兜底：同一 qa_record 已有进行中的纠正候选 → 回滚并返回它。"""
    db = db_factory()
    try:
        db.add(Experience(
            id="existing", kb_id=kb_id, qa_record_id="r1", title="旧", content="旧内容",
            source="correction", status="candidate", evidence="{}",
        ))
        db.commit()
    finally:
        db.close()

    state = run_candidate_graph(
        {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
         "question": "q", "answer": "a", "user_input": "新纠正"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )

    assert state["created"] is False
    assert state["experience_id"] == "existing"
    assert len(rows(db_factory)) == 1          # 没多写一条


# ---------- evidence 结构（Day 19/23/25 要读，一次定好）----------


def test_evidence_structure(db_factory, kb_id):
    state = run_candidate_graph(
        {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
         "question": "q", "answer": "a", "user_input": "  远程办公每天补贴 30 元  ",
         "submitted_by": "alice"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    saved = rows(db_factory)
    assert len(saved) == 1 and saved[0].id == state["experience_id"]

    evidence = json.loads(saved[0].evidence)
    assert set(evidence) == {
        "extract_version", "user_input", "quotes", "submitted_by", "compare",
        "pre_review",   # Day 25：预审明细进 evidence，不新开列
    }
    assert evidence["user_input"] == "远程办公每天补贴 30 元"   # strip 后的原文
    assert evidence["submitted_by"] == "alice"
    assert evidence["extract_version"].startswith("extract-v1:")
    assert evidence["quotes"] == ["远程办公每天补贴 30 元"]

    # compare 子对象只放留存信息；relation / target 已有独立列，不重复存
    assert set(evidence["compare"]) == {
        "compare_version", "similarity", "reason", "compare_failed", "matches"
    }
    assert evidence["compare"]["compare_version"].startswith("compare-v1:")
    assert evidence["compare"]["compare_failed"] is False


def test_manual_evidence_has_no_extract_version(db_factory, kb_id):
    """manual 没过 LLM，不能编造版本号（否则 Day 21 分析数据被污染）。"""
    run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    evidence = json.loads(rows(db_factory)[0].evidence)
    assert evidence["extract_version"] is None
    assert evidence["quotes"] == []


def test_related_chunks_are_stored_as_json(db_factory, kb_id):
    run_candidate_graph(
        {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
         "question": "q", "answer": "a", "user_input": "纠正",
         "related_chunks": ["c1", "c2"]},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    assert json.loads(rows(db_factory)[0].related_chunks) == ["c1", "c2"]


# ---------- 预审节点（Day 25） ----------


def test_pre_review_writes_fields_and_detail(db_factory, kb_id, stub_pre_review):
    """节点结果必须同时落到两列和 evidence.pre_review（审核台靠明细显示矛盾原文）。"""
    run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    saved = rows(db_factory)[0]
    assert saved.pre_review_status == "pass"
    assert saved.pre_review_reason == "未发现与文档矛盾（测试桩）"
    # Day 17 的占位值不能再出现（新写入的必须不是它）
    assert saved.pre_review_reason != PRE_REVIEW_PLACEHOLDER

    evidence = json.loads(saved.evidence)
    assert evidence["pre_review"]["status"] == "pass"
    assert evidence["pre_review"]["contradicting"] == []
    assert "policy" in evidence["pre_review"]["versions"]


def test_pre_review_failed_lands_as_null_not_pass(db_factory, kb_id, stub_pre_review):
    """failed → NULL + 「预审未完成」前缀。**绝不能是 pass**（变异锁）。"""
    stub_pre_review.decision = Decision(DECISION_FAILED, "预审未完成：冲突检测调用失败")

    state = run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )

    assert state["created"] is True          # 预审失败不影响候选创建
    saved = rows(db_factory)[0]
    assert saved.pre_review_status is None
    assert saved.pre_review_status != "pass"
    assert saved.pre_review_reason.startswith("预审未完成")
    assert json.loads(saved.evidence)["pre_review"]["status"] == "failed"


def test_pre_review_exception_does_not_block_candidate(db_factory, kb_id, stub_pre_review):
    """预审自己炸了也不能让用户这条纠正丢掉（异常隔离的双保险）。"""
    stub_pre_review.error = RuntimeError("向量库挂了")

    state = run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )

    assert state["created"] is True
    saved = rows(db_factory)[0]
    assert saved.pre_review_status is None
    assert "RuntimeError" in saved.pre_review_reason


def test_pre_review_node_is_reached(db_factory, kb_id, stub_pre_review):
    """节点必须真的被跑到，而且拿到的是提取后的 title/scope/content 与 related_chunks。"""
    run_candidate_graph(
        {"source": "correction", "kb_id": kb_id, "qa_record_id": "r1",
         "question": "远程办公补贴多少", "answer": "不知道",
         "user_input": "远程办公每天补贴 30 元", "related_chunks": ["c1", "c2"]},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    assert len(stub_pre_review.calls) == 1
    kwargs = stub_pre_review.calls[0]
    assert kwargs["kb_id"] == kb_id
    assert kwargs["related_chunks"] == ["c1", "c2"]
    assert kwargs["question"] == "远程办公补贴多少"


# ---------- 与 Day 16 的边界：创建不是迁移 ----------


def test_save_does_not_write_status_changes(db_factory, kb_id):
    """Day 18 验收是「5 通过 + 3 驳回 = 8 条日志」，创建写日志会让这个数对不上。"""
    run_candidate_graph(
        {"source": "manual", "kb_id": kb_id,
         "manual_title": "t", "manual_content": "c"},
        session_factory=db_factory, llm=FakeLLM(correction_candidate()),
        embeddings=FakeEmbeddings(),
    )
    db = db_factory()
    try:
        assert db.query(StatusChange).count() == 0
    finally:
        db.close()


# ---------- 入口校验 ----------


def test_unknown_source_is_rejected(db_factory, kb_id):
    with pytest.raises(ValueError) as exc:
        run_candidate_graph(
            {"source": "automatic", "kb_id": kb_id, "user_input": "x"},
            session_factory=db_factory, llm=FakeLLM(None),
            embeddings=FakeEmbeddings(),
        )
    assert "未知的候选来源" in str(exc.value)
    assert rows(db_factory) == []


def test_blank_user_input_is_rejected(db_factory, kb_id):
    with pytest.raises(ValueError) as exc:
        run_candidate_graph(
            {"source": "correction", "kb_id": kb_id, "user_input": "   "},
            session_factory=db_factory, llm=FakeLLM(None),
            embeddings=FakeEmbeddings(),
        )
    assert "不能为空" in str(exc.value)


def test_manual_requires_title_and_content(db_factory, kb_id):
    with pytest.raises(ValueError):
        run_candidate_graph(
            {"source": "manual", "kb_id": kb_id,
             "manual_title": "  ", "manual_content": "c"},
            session_factory=db_factory, llm=FakeLLM(None),
            embeddings=FakeEmbeddings(),
        )
    with pytest.raises(ValueError):
        run_candidate_graph(
            {"source": "manual", "kb_id": kb_id,
             "manual_title": "t", "manual_content": ""},
            session_factory=db_factory, llm=FakeLLM(None),
            embeddings=FakeEmbeddings(),
        )
    assert rows(db_factory) == []
